import json
from decimal import Decimal
from time import sleep
from unittest import result
from uuid import UUID

import requests

from django.contrib.auth import (
    authenticate,
    get_user_model,
    login,
    logout,
    update_session_auth_hash,
)
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction, OperationalError, connection
from django.db.models import Count, Q, F
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods, require_POST, require_GET

from myapp.forms import ItemForm
from myapp.models import Inventory, Item, Location, ValuationRun, ValuationSourceResult, ValuationSourceResult, ComparableListing, Category, AttachmentType, Attachment, InventoryValueSnapshot
from .reports.csv import build_csv_report
from .reports.pdf import build_pdf_report

from inventory_manager.pipeline.ebay_client import search_ebay, search_ebay_category_catalog, suggest_ebay_categories, get_common_ebay_categories
from inventory_manager.pipeline.poc_valuation import estimate, summarize_comparables
from inventory_manager.pipeline.comparables import normalize_title, select_sectional_fallback
import logging
from django.conf import settings
from inventory_manager.pipeline.ml_comparables import select_ml_comparables, load_comparable_model
from datetime import timedelta
from inventory_manager.pipeline.schemas import Listing

def _attachment_file_url(attachment):
    """Keep private storage paths out of API responses."""
    return reverse("attachment-file", kwargs={"attachment_id": attachment.public_id})


def _primary_photo_url(item):
    """URL of the item's primary (or newest) photo, or None."""
    photo = item.attachments.filter(
        file_type="photo",
        archived_at__isnull=True,
    ).order_by("-is_primary", "-uploaded_at").first()
    if photo and photo.file:
        return _attachment_file_url(photo)
    return None


@ensure_csrf_cookie
def auth_csrf(request):
    return JsonResponse({"detail": "CSRF cookie set"})


@require_POST
def auth_login(request):
    try:
        credentials = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    if not isinstance(credentials, dict):
        return JsonResponse({"error": "Username and password are required."}, status=400)

    username = credentials.get("username", "")
    password = credentials.get("password", "")
    if (
        not isinstance(username, str)
        or not isinstance(password, str)
        or not username
        or not password
    ):
        return JsonResponse({"error": "Username and password are required."}, status=400)

    user = authenticate(request, username=username, password=password)
    if user is None:
        return JsonResponse({"error": "Invalid username or password."}, status=401)

    login(request, user)
    return JsonResponse({
        "authenticated": True,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
    })


@require_POST
def auth_register(request):
    try:
        payload = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    fields = {}
    for name in ("first_name", "last_name", "email", "username", "password", "password_confirm"):
        value = payload.get(name, "")
        if not isinstance(value, str):
            value = ""
        fields[name] = value if name.startswith("password") else value.strip()

    errors = {}
    labels = {
        "first_name": "First name",
        "last_name": "Last name",
        "email": "Email",
        "username": "Username",
        "password": "Password",
        "password_confirm": "Password confirmation",
    }
    for name, label in labels.items():
        if not fields[name]:
            errors[name] = [f"{label} is required."]

    User = get_user_model()

    if fields["email"] and "email" not in errors:
        try:
            validate_email(fields["email"])
        except ValidationError:
            errors["email"] = ["Enter a valid email address."]
        else:
            if User.objects.filter(email__iexact=fields["email"]).exists():
                errors["email"] = ["An account with this email already exists."]

    if fields["username"] and User.objects.filter(username__iexact=fields["username"]).exists():
        errors["username"] = ["This username is already taken."]

    if fields["password"] and fields["password_confirm"] and fields["password"] != fields["password_confirm"]:
        errors["password_confirm"] = ["Passwords do not match."]

    if fields["password"] and "password_confirm" not in errors:
        candidate = User(
            username=fields["username"],
            email=fields["email"],
            first_name=fields["first_name"],
            last_name=fields["last_name"],
        )
        try:
            validate_password(fields["password"], user=candidate)
        except ValidationError as e:
            errors["password"] = list(e.messages)

    if errors:
        first_error = next(iter(errors.values()))[0]
        return JsonResponse({"error": first_error, "errors": errors}, status=400)

    with transaction.atomic():
        user = User.objects.create_user(
            username=fields["username"],
            email=fields["email"],
            password=fields["password"],
            first_name=fields["first_name"],
            last_name=fields["last_name"],
        )
        Inventory.objects.create(owner=user, name="My Inventory")

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return JsonResponse(
        {"authenticated": True, "username": user.get_username(), "first_name": user.first_name, "last_name": user.last_name},
        status=201,
    )


@require_POST
def auth_logout(request):
    logout(request)
    return JsonResponse({"authenticated": False})


ACCOUNT_FIELDS = {
    "first_name": "First name",
    "last_name": "Last name",
    "email": "Email",
}


def _account_payload(user):
    return {
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "username": user.get_username(),
    }


@require_http_methods(["GET", "PATCH"])
def account_api(request):
    """Read or update the signed-in user's own profile. There is no user id in
    the URL, so one account can never address another."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    user = request.user

    if request.method == "GET":
        return JsonResponse({"success": True, "account": _account_payload(user)})

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    if not isinstance(data, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)
    if not data or set(data) - set(ACCOUNT_FIELDS):
        return JsonResponse({
            "error": "Provide only a first name, last name, and/or email to update.",
        }, status=400)

    errors = {}
    fields = {}
    for name, value in data.items():
        if not isinstance(value, str):
            errors[name] = ["Enter text for this field."]
            continue
        fields[name] = value.strip()
        if not fields[name]:
            errors[name] = [f"{ACCOUNT_FIELDS[name]} is required."]

    User = get_user_model()

    if fields.get("email") and "email" not in errors:
        try:
            validate_email(fields["email"])
        except ValidationError:
            errors["email"] = ["Enter a valid email address."]
        else:
            if (
                User.objects
                .filter(email__iexact=fields["email"])
                .exclude(pk=user.pk)
                .exists()
            ):
                errors["email"] = ["An account with this email already exists."]

    if not errors:
        for name, value in fields.items():
            setattr(user, name, value)
        # Field validation enforces the model's max_length for each column.
        try:
            user.clean_fields(exclude=[
                field.name for field in User._meta.fields if field.name not in fields
            ])
        except ValidationError as error:
            errors = error.message_dict

    if errors:
        user.refresh_from_db()
        first_error = next(iter(errors.values()))[0]
        return JsonResponse({"error": first_error, "errors": errors}, status=400)

    user.save(update_fields=list(fields))
    return JsonResponse({"success": True, "account": _account_payload(user)})


@require_POST
def change_password_api(request):
    """Change the signed-in user's password and keep this session signed in.

    update_session_auth_hash() rotates this session's key, so the client must
    store the new session cookie. Other sessions for the user are signed out.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    if not isinstance(data, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)

    fields = {}
    for name in ("current_password", "new_password", "new_password_confirm"):
        value = data.get(name, "")
        fields[name] = value if isinstance(value, str) else ""

    errors = {}
    labels = {
        "current_password": "Current password",
        "new_password": "New password",
        "new_password_confirm": "Password confirmation",
    }
    for name, label in labels.items():
        if not fields[name]:
            errors[name] = [f"{label} is required."]

    user = request.user

    if fields["current_password"] and not user.check_password(fields["current_password"]):
        errors["current_password"] = ["Your current password is incorrect."]

    if (
        fields["new_password"]
        and fields["new_password_confirm"]
        and fields["new_password"] != fields["new_password_confirm"]
    ):
        errors["new_password_confirm"] = ["Passwords do not match."]

    if fields["new_password"] and not errors:
        if fields["new_password"] == fields["current_password"]:
            errors["new_password"] = [
                "New password must be different from your current password."
            ]
        else:
            try:
                validate_password(fields["new_password"], user=user)
            except ValidationError as e:
                errors["new_password"] = list(e.messages)

    if errors:
        first_error = next(iter(errors.values()))[0]
        return JsonResponse({"error": first_error, "errors": errors}, status=400)

    user.set_password(fields["new_password"])
    user.save(update_fields=["password"])
    update_session_auth_hash(request, user)
    return JsonResponse({"success": True})


def _delete_attachment_files(storage, names):
    """Remove uploaded files once their rows are gone. A file that is already
    missing or locked must not undo a deletion that has been committed."""
    for name in names:
        try:
            storage.delete(name)
        except OSError:
            pass


@require_POST
def delete_account_api(request):
    """Permanently delete the signed-in user's own account after re-checking
    their password, then sign this session out.

    Deleting the user cascades to their inventories, categories, locations,
    items, attachments and valuations. Uploaded files are removed from
    storage only after the database transaction commits, so a failed
    deletion leaves both the account and its files intact.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    if not isinstance(data, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)

    password = data.get("password", "")
    if not isinstance(password, str) or not password:
        errors = {"password": ["Password is required."]}
        return JsonResponse({"error": errors["password"][0], "errors": errors}, status=400)

    user = request.user
    if not user.check_password(password):
        errors = {"password": ["Your password is incorrect."]}
        return JsonResponse({"error": errors["password"][0], "errors": errors}, status=400)

    # Archived rows are deleted too, so collect every file the user owns.
    attachments = Attachment.objects.filter(item__inventory__owner=user).exclude(file="")
    storage = Attachment._meta.get_field("file").storage
    file_names = list(attachments.values_list("file", flat=True))

    with transaction.atomic():
        user.delete()
        transaction.on_commit(lambda: _delete_attachment_files(storage, file_names))

    logout(request)
    return JsonResponse({"success": True, "deleted": True})

ACTIVE_INVENTORY_KEY = "active_inventory_id"

def _lock_inventory_owner(user):
    """Serialize inventory changes for one owner inside transaction.atomic()."""
    User = get_user_model()
    owners = User.objects.filter(pk=user.pk)
    if connection.vendor == "sqlite":
        # SELECT FOR UPDATE has no effect on SQLite. This no-op write takes
        # its writer lock BEFORE reading how many usable inventories remain.
        # No user data changes; a second archive must wait or safely retry.
        pk_field = User._meta.pk.attname
        for attempt in range(6):
            try:
                with transaction.atomic():
                    owners.update(**{pk_field: F(pk_field)})
                return
            except OperationalError as error:
                is_locked = any(
                    word in str(error).lower()
                    for word in ("locked", "busy")
                )
                if not is_locked or attempt == 5:
                    raise
                sleep(0.01 * (2 ** attempt))
    else:
        owners.select_for_update().get()


def _inventory_busy_response(error):
    """Turn SQLite write contention into a retryable error, not a failed save."""
    if connection.vendor != "sqlite" or not any(
        word in str(error).lower() for word in ("locked", "busy")
    ):
        raise error
    return JsonResponse({
        "success": False,
        "error": "Your inventories are being updated. Please try again.",
    }, status=409)


def _active_inventory(request, *, persist_fallback=True):
    inventories = Inventory.objects.filter(
        owner=request.user,
        archived_at__isnull=True,
    ).order_by("created_at", "pk")

    saved_id = request.session.get(ACTIVE_INVENTORY_KEY)
    inventory = None

    if saved_id:
        try:
            inventory = inventories.filter(
                public_id=UUID(str(saved_id))
            ).first()
        except (ValueError, TypeError, AttributeError):
            pass

    if inventory is None:
        inventory = inventories.first()

        if inventory:
            if saved_id or persist_fallback:
                request.session[ACTIVE_INVENTORY_KEY] = str(inventory.public_id)
        else:
            request.session.pop(ACTIVE_INVENTORY_KEY, None)

    return inventory


@require_http_methods(["GET", "POST"])
def inventories_api(request):
    try:
        is_authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    if request.method == "GET":
        active = _active_inventory(request)

        inventories = (
            Inventory.objects
            .filter(
                owner=request.user,
                archived_at__isnull=True,
            )
            .annotate(
                item_count=Count(
                    "items",
                    filter=Q(items__archived_at__isnull=True),
                )
            )
            .order_by("created_at", "pk")
        )

        return JsonResponse({
            "success": True,
            "active_inventory_id": (
                str(active.public_id) if active else None
            ),
            "inventories": [
                {
                    "public_id": str(inv.public_id),
                    "name": inv.name,
                    "description": inv.description,
                    "item_count": inv.item_count,
                }
                for inv in inventories
            ],
        })

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"error": "Invalid JSON."},
            status=400,
        )

    if not isinstance(data, dict):
        return JsonResponse(
            {"error": "Expected a JSON object."},
            status=400,
        )

    fields = {
        "name": data.get("name", ""),
        "description": data.get("description", ""),
        "inventory_type": data.get("inventory_type", "personal"),
        "default_currency": data.get("default_currency", "USD"),
    }

    if not all(isinstance(value, str) for value in fields.values()):
        return JsonResponse(
            {"error": "Invalid inventory fields."},
            status=400,
        )

    inventory = Inventory(
        owner=request.user,
        name=fields["name"].strip(),
        description=fields["description"],
        inventory_type=fields["inventory_type"],
        default_currency=fields["default_currency"].upper(),
    )

    try:
        with transaction.atomic():
            _lock_inventory_owner(request.user)
            inventory.full_clean()
            inventory.save()
    except ValidationError as error:
        return JsonResponse({
            "success": False,
            "errors": (
                error.message_dict
                if hasattr(error, "message_dict")
                else {"non_field_errors": error.messages}
            ),
        }, status=400)
    except IntegrityError:
        return JsonResponse(
            {"error": "Inventory could not be created."},
            status=409,
        )
    except OperationalError as error:
        return _inventory_busy_response(error)

    request.session[ACTIVE_INVENTORY_KEY] = str(
        inventory.public_id
    )

    return JsonResponse({
        "success": True,
        "inventory": {
            "public_id": str(inventory.public_id),
            "name": inventory.name,
        },
        "active_inventory_id": str(inventory.public_id),
    }, status=201)


@require_POST
def select_inventory_api(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"error": "Invalid JSON."},
            status=400,
        )

    if not isinstance(data, dict):
        return JsonResponse(
            {"error": "Expected a JSON object."},
            status=400,
        )

    raw_id = data.get("inventory_id")

    try:
        inventory_id = UUID(raw_id) if isinstance(raw_id, str) else None
    except ValueError:
        inventory_id = None

    if inventory_id is None:
        return JsonResponse(
            {"error": "Invalid inventory ID."},
            status=400,
        )

    inventory = Inventory.objects.filter(
        public_id=inventory_id,
        owner=request.user,
        archived_at__isnull=True,
    ).first()

    if inventory is None:
        return JsonResponse(
            {"error": "Inventory not found."},
            status=404,
        )

    request.session[ACTIVE_INVENTORY_KEY] = str(
        inventory.public_id
    )

    return JsonResponse({
        "success": True,
        "active_inventory_id": str(inventory.public_id),
    })

@require_http_methods(["PATCH"])
def update_inventory_api(request, inventory_id):
    """Rename or describe an owned, unarchived inventory without switching it."""
    try:
        is_authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    if not isinstance(data, dict):
        return JsonResponse({"error": "Expected a JSON object."}, status=400)
    if not data or set(data) - {"name", "description"}:
        return JsonResponse({
            "error": "Provide only a name and/or description to update.",
        }, status=400)

    errors = {}
    for field, value in data.items():
        if not isinstance(value, str):
            errors[field] = ["Enter text for this field."]
    if "name" in data and isinstance(data["name"], str):
        # Model.clean() runs after field validation, so trim BEFORE full_clean
        # to reject whitespace-only names and validate the stored length.
        data["name"] = data["name"].strip()
        if not data["name"]:
            errors["name"] = ["Inventory name is required."]
    if errors:
        return JsonResponse({"success": False, "errors": errors}, status=400)

    try:
        with transaction.atomic():
            _lock_inventory_owner(request.user)
            inventory = Inventory.objects.filter(
                public_id=inventory_id,
                owner=request.user,
                archived_at__isnull=True,
            ).first()
            if inventory is None:
                return JsonResponse({"error": "Inventory not found."}, status=404)

            for field, value in data.items():
                setattr(inventory, field, value)
            inventory.full_clean()
            inventory.save(update_fields=[*data, "updated_at"])
            active = _active_inventory(request)
    except ValidationError as error:
        return JsonResponse({
            "success": False,
            "errors": (
                error.message_dict
                if hasattr(error, "message_dict")
                else {"non_field_errors": error.messages}
            ),
        }, status=400)
    except IntegrityError:
        return JsonResponse({
            "error": "An active inventory with this name already exists.",
        }, status=409)
    except OperationalError as error:
        return _inventory_busy_response(error)

    return JsonResponse({
        "success": True,
        "inventory": {
            "public_id": str(inventory.public_id),
            "name": inventory.name,
            "description": inventory.description,
        },
        "active_inventory_id": str(active.public_id) if active else None,
    })


@require_POST
def archive_inventory_api(request, inventory_id):
    """Soft-archive an owned inventory, always leaving a usable replacement."""
    try:
        is_authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        with transaction.atomic():
            _lock_inventory_owner(request.user)
            inventories = Inventory.objects.filter(
                owner=request.user,
                archived_at__isnull=True,
            )
            inventory = inventories.filter(public_id=inventory_id).first()
            if inventory is None:
                return JsonResponse({"error": "Inventory not found."}, status=404)
            if not inventories.exclude(pk=inventory.pk).exists():
                return JsonResponse({
                    "success": False,
                    "error": (
                        "You must keep at least one active inventory. "
                        "Create another inventory before archiving this one."
                    ),
                }, status=409)

            inventory.archived_at = timezone.now()
            inventory.save(update_fields=["archived_at", "updated_at"])
            # Reuse the existing selection rules. A valid selected inventory
            # stays selected; an archived/stale selection falls back to the
            # oldest remaining owned inventory (created_at, then pk).
            active = _active_inventory(request, persist_fallback=False)
    except OperationalError as error:
        return _inventory_busy_response(error)

    return JsonResponse({
        "success": True,
        "archived_inventory_id": str(inventory.public_id),
        "active_inventory_id": str(active.public_id),
    })

def dashboard_summary(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    user = request.user
    user_inventory = _active_inventory(request)
    inventory_id = str(user_inventory.public_id) if user_inventory else None

    items = (
        Item.objects
        .select_related("category")
        .filter(
            inventory=user_inventory,
            archived_at__isnull=True,
        )
        .order_by("-updated_at")
    )

    total_items = items.count()
    estimated_value = Decimal("0.00")
    purchase_value = Decimal("0.00")
    category_totals = {}

    recent_items = []

    for item in items:
        current_value = item.effective_value or Decimal("0.00")
        current_purchase = item.purchase_amount or Decimal("0.00")

        estimated_value += current_value
        purchase_value += current_purchase

        category_name = (
            item.category.name
            if item.category
            else "Uncategorized"
        )

        category_totals[category_name] = (
            category_totals.get(
                category_name,
                Decimal("0.00"),
            )
            + current_value
        )

    for item in items[:5]:
        attachment = item.attachments.filter(
            file_type="photo", archived_at__isnull=True,
        ).order_by("-is_primary", "-uploaded_at").first()
        image_url = _attachment_file_url(attachment) if attachment and attachment.file else None

        recent_items.append(
            {
                "public_id": str(item.public_id),
                "name": item.name,
                "category": (
                    item.category.name
                    if item.category
                    else "Uncategorized"
                ),
                "value": float(
                    item.effective_value
                    or Decimal("0.00")
                ),
                "date": item.updated_at.strftime(
                    "%b %d, %Y"
                ).replace(" 0", " "),
                "icon": "inventory_2",
                "image_url": image_url,
            }
        )

    category_data = [
        {
            "name": name,
            "value": float(value),
        }
        for name, value in sorted(
            category_totals.items(),
            key=lambda pair: pair[1],
            reverse=True,
        )
    ]

    last_month_end = timezone.localdate().replace(day=1) - timedelta(days=1)
    baseline = InventoryValueSnapshot.objects.filter(
        inventory=user_inventory,
        month_end=last_month_end,
    ).first()

    def percent_change(current, previous):
        if previous is None or previous == 0:
            return None
        return float(round((current - previous) / previous * 100, 1))
    
    payload = {
        "summary": {
            "total_items": total_items,
            "estimated_value": float(estimated_value),
            "purchase_value": float(purchase_value),
            "estimated_value_change_pct": percent_change(
                estimated_value, baseline.estimated_value if baseline else None
            ),
            "purchase_value_change_pct": percent_change(
                purchase_value, baseline.purchase_value if baseline else None
            ),
            "items_needing_attention": items.filter(
                valuation_date__isnull=True
            ).count(),
        },
        "category_data": category_data,
        "recent_items": recent_items,
        "inventory_id": inventory_id,
    }

    return JsonResponse(payload)

@require_http_methods(["GET"])
def csv_report_api(request):
    """Generate a CSV report for the user's active inventory."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    # Use the currently selected inventory.
    inventory = _active_inventory(request)

    if inventory is None:
        return JsonResponse(
            {"error": "No active inventory found."},
            status=404,
        )

    # REPORT OPTIONS
    # --------------------------------------------------------
    category_id = request.GET.get("category")
    include_purchase_prices = request.GET.get("purchase_prices") == "1"
    include_current_values = request.GET.get("current_values") == "1"
    include_serial_numbers = request.GET.get("serial_numbers") == "1"

    # GET INVENTORY ITEMS
    # --------------------------------------------------------
    items = (
        Item.objects.select_related("category", "location")
        .filter(
            inventory=inventory,
            archived_at__isnull=True,
        )
        .order_by("category__name", "name")
    )

    # OPTIONAL CATEGORY FILTER
    # --------------------------------------------------------
    if category_id:
        try:
            category_uuid = UUID(category_id)
        except ValueError:
            return JsonResponse(
                {"error": "Invalid category ID."},
                status=400,
            )

        category = Category.objects.filter(
            public_id=category_uuid,
            inventory=inventory,
            archived_at__isnull=True,
        ).first()
        if category is None:
            return JsonResponse(
                {"error": "Category not found."},
                status=404,
            )

        items = items.filter(category=category)

    response = HttpResponse(
        build_csv_report(
            items,
            include_purchase_prices=include_purchase_prices,
            include_current_values=include_current_values,
            include_serial_numbers=include_serial_numbers,
        ),
        content_type="text/csv; charset=utf-8",
    )
    response["Content-Disposition"] = 'attachment; filename="coverworth-report.csv"'
    return response


@require_http_methods(["GET"])
def pdf_report_api(request):
    """Generate a PDF report for the user's active inventory."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    inventory = _active_inventory(request)
    if inventory is None:
        return JsonResponse(
            {"error": "No active inventory found."},
            status=404,
        )

    category_id = request.GET.get("category")
    include_purchase_prices = request.GET.get("purchase_prices") == "1"
    include_current_values = request.GET.get("current_values") == "1"
    include_serial_numbers = request.GET.get("serial_numbers") == "1"
    include_photos = request.GET.get("photos") == "1"
    include_receipts = request.GET.get("receipts") == "1"

    items = (
        Item.objects.select_related("category", "location")
        .prefetch_related("attachments")
        .filter(
            inventory=inventory,
            archived_at__isnull=True,
        )
        .order_by("category__name", "name")
    )

    category_name = None
    if category_id:
        try:
            category_uuid = UUID(category_id)
        except ValueError:
            return JsonResponse(
                {"error": "Invalid category ID."},
                status=400,
            )

        category = Category.objects.filter(
            public_id=category_uuid,
            inventory=inventory,
            archived_at__isnull=True,
        ).first()
        if category is None:
            return JsonResponse(
                {"error": "Category not found."},
                status=404,
            )

        category_name = category.name
        items = items.filter(category=category)

    response = HttpResponse(
        build_pdf_report(
            items,
            category_name,
            include_purchase_prices=include_purchase_prices,
            include_current_values=include_current_values,
            include_serial_numbers=include_serial_numbers,
            include_photos=include_photos,
            include_receipts=include_receipts,
        ),
        content_type="application/pdf",
    )
    response["Content-Disposition"] = 'attachment; filename="coverworth-report.pdf"'
    return response


def location_payload(location):
    return {
        "public_id": str(location.public_id),
        "name": location.name,
        "description": location.description,
        "parent_id": str(location.parent.public_id) if location.parent_id else None,
        "path": location.path,
    }


def _location_options(inventory):
    locations = Location.objects.filter(
        inventory=inventory,
        archived_at__isnull=True,
    ).select_related("parent")
    return sorted(
        (location_payload(location) for location in locations),
        key=lambda location: (location["path"].casefold(), location["public_id"]),
    )


def _field_validation_response(error):
    errors = (
        error.message_dict
        if hasattr(error, "message_dict")
        else {"non_field_errors": error.messages}
    )
    first_error = next(iter(errors.values()))[0]
    return JsonResponse({"success": False, "error": first_error, "errors": errors}, status=400)


def _json_object(request):
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValidationError("Invalid JSON request body.")
    if not isinstance(data, dict):
        raise ValidationError("Expected a JSON object.")
    return data


def _item_request_data(request):
    data = _json_object(request) if request.content_type == "application/json" else request.POST
    location = data.get("location")
    if location is not None and not isinstance(location, str):
        raise ValidationError({"location": "Choose an active location in this inventory."})
    return data


def _save_item_form_response(request, inventory, item=None):
    data = _item_request_data(request)
    editing = item is not None
    with transaction.atomic():
        _lock_inventory_owner(request.user)
        inventory = get_object_or_404(
            Inventory, pk=inventory.pk, owner=request.user, archived_at__isnull=True,
        )
        if editing:
            item = get_object_or_404(
                Item.objects.select_related("location"),
                Q(archived_at__isnull=True) | Q(is_archived=True),
                pk=item.pk, inventory=inventory,
            )
        form = ItemForm(inventory, data, instance=item)
        if not form.is_valid():
            return JsonResponse({
                'success': False,
                'errors': {field: error[0] for field, error in form.errors.items()},
            }, status=400)
        item = form.save()
        action = "updated" if editing else "added"
        return JsonResponse({
            'success': True,
            'message': f"Item '{item.name}' {action} successfully!",
            'item_id': str(item.public_id),
        })


def _update_location_fields(location, data):
    unknown_fields = set(data) - {"name", "description", "parent_id"}
    if unknown_fields:
        raise ValidationError({
            field: "This field cannot be set on a location."
            for field in sorted(unknown_fields)
        })
    for field in ("name", "description"):
        value = data.get(field, getattr(location, field))
        if not isinstance(value, str):
            raise ValidationError({field: "Enter text for this field."})
        setattr(location, field, value.strip())

    if "parent_id" in data:
        parent_id = data["parent_id"]
        if parent_id is None:
            location.parent = None
        else:
            try:
                if not isinstance(parent_id, str):
                    raise ValueError
                parent_uuid = UUID(parent_id)
            except (ValueError, TypeError, AttributeError):
                raise ValidationError({"parent_id": "Choose an active parent location in this inventory."})
            parent = Location.objects.filter(
                public_id=parent_uuid,
                inventory=location.inventory,
                archived_at__isnull=True,
            ).first()
            if parent is None:
                raise ValidationError({"parent_id": "Choose an active parent location in this inventory."})
            location.parent = parent

    try:
        location.full_clean()
    except ValidationError as error:
        errors = error.message_dict if hasattr(error, "message_dict") else {"non_field_errors": error.messages}
        if "parent" in errors:
            errors["parent_id"] = errors.pop("parent")
        raise ValidationError(errors) from error


@require_http_methods(["GET", "POST"])
def location_list_api(request, inventory_id):
    """List or create active locations within one owned, active inventory."""
    try:
        authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        if request.method == "GET":
            inventory = get_object_or_404(
                Inventory, public_id=inventory_id,
                owner=request.user, archived_at__isnull=True,
            )
            return JsonResponse({
                "success": True,
                "inventory": {"public_id": str(inventory.public_id), "name": inventory.name},
                "locations": _location_options(inventory),
            })

        data = _json_object(request)
        with transaction.atomic():
            # The same owner lock protects parent changes, archive checks, and
            # item assignment so a concurrent save cannot bypass those checks.
            _lock_inventory_owner(request.user)
            inventory = get_object_or_404(
                Inventory, public_id=inventory_id,
                owner=request.user, archived_at__isnull=True,
            )
            location = Location(inventory=inventory)
            _update_location_fields(location, data)
            location.save()
            payload = location_payload(location)
        return JsonResponse({"success": True, "location": payload}, status=201)
    except Http404:
        return JsonResponse({"success": False, "error": "Inventory not found."}, status=404)
    except ValidationError as error:
        return _field_validation_response(error)
    except IntegrityError:
        return JsonResponse({"success": False, "error": "A location with this name already exists here."}, status=409)
    except OperationalError as error:
        return _inventory_busy_response(error)


@require_http_methods(["PATCH", "DELETE"])
def location_detail_api(request, location_id):
    """Edit a location or archive an empty location without moving belongings."""
    try:
        authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        data = _json_object(request) if request.method == "PATCH" else None
        with transaction.atomic():
            _lock_inventory_owner(request.user)
            location = get_object_or_404(
                Location.objects.select_related("inventory", "parent"),
                public_id=location_id,
                inventory__owner=request.user,
                inventory__archived_at__isnull=True,
                archived_at__isnull=True,
            )
            if request.method == "DELETE":
                if location.sub_locations.filter(archived_at__isnull=True).exists():
                    raise ValidationError("Move or archive this location's child locations before archiving it.")
                if location.items.filter(archived_at__isnull=True).exists():
                    raise ValidationError("Move or unassign the items in this location before archiving it.")
                location.archived_at = timezone.now()
                location.save(update_fields=["archived_at", "updated_at"])
                return JsonResponse({"success": True, "message": "Location archived."})

            _update_location_fields(location, data)
            location.save()
            payload = location_payload(location)
        return JsonResponse({"success": True, "location": payload})
    except Http404:
        return JsonResponse({"success": False, "error": "Location not found."}, status=404)
    except ValidationError as error:
        return _field_validation_response(error)
    except IntegrityError:
        return JsonResponse({"success": False, "error": "A location with this name already exists here."}, status=409)
    except OperationalError as error:
        return _inventory_busy_response(error)


def _filter_items_by_location(items, inventory, value):
    value = (value or "").strip()
    if not value:
        return items
    if value == "unassigned":
        return items.filter(location__isnull=True)
    try:
        location_id = UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise ValidationError({"location": "Choose an active location in this inventory."})
    location = Location.objects.filter(
        public_id=location_id, inventory=inventory, archived_at__isnull=True,
    ).first()
    if location is None:
        raise ValidationError({"location": "Choose an active location in this inventory."})
    return items.filter(location=location)


def item_list(request):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401
        )

    active_inventory = _active_inventory(request)

    items = (
        Item.objects
        .select_related(
            "inventory",
            "category",
            "location",
            "accepted_valuation_run",
        )
        .filter(
            inventory=active_inventory,
            archived_at__isnull=True,
        )
        .order_by("-updated_at")
    )

    query = request.GET.get("q", "").strip()
    if query:
        items = items.filter(
            Q(name__icontains=query)
            | Q(brand__icontains=query)
            | Q(model_number__icontains=query)
            | Q(serial_number__icontains=query)
            | Q(category__name__icontains=query)
            | Q(location__name__icontains=query)
        )

    try:
        items = _filter_items_by_location(
            items,
            active_inventory,
            request.GET.get("location"),
        )
    except ValidationError as error:
        return _field_validation_response(error)

    try:
        limit = int(request.GET.get("limit", ""))
    except ValueError:
        limit = 0
    if limit > 0:
        items = items[:min(limit, 50)]


    payload = {
        "items": [
            {
                "public_id": str(item.public_id),
                "name": item.name,
                "inventory": item.inventory.name,
                "category": (
                    item.category.name
                    if item.category
                    else None
                ),
                "category_id": str(item.category.public_id) if item.category_id else None,
                "location": (
                    item.location.path
                    if item.location
                    else None
                ),
                "location_id": str(item.location.public_id) if item.location_id else None,
                "quantity": item.quantity,
                "condition": item.condition,
                "purchase_value": (
                    float(item.purchase_amount)
                    if item.purchase_amount is not None
                    else None
                ),
                "estimated_value": (
                    float(item.effective_value)
                    if item.effective_value is not None
                    else None
                ),
                "effective_value": (
                    str(item.effective_value)
                    if item.effective_value is not None
                    else None
                ),
                "effective_value_source": item.effective_value_source,
                "accepted_ebay_category": (
                 item.accepted_valuation_run.input_snapshot.get("ebay_category_label")
                 if item.accepted_valuation_run and item.effective_value_source == "estimated"
                 else None
                ),
                "undo_valuation_run_id": (
                    str(item.accepted_valuation_run.public_id)
                    if item.accepted_valuation_run
                    and item.valuation_undo_snapshot is not None
                    and item.manual_value is None
                    else None
                ),
                "valuation_date": (
                    item.valuation_date.isoformat() if item.valuation_date else None
                ),
                "updated_at": item.updated_at.isoformat(),
                "primary_photo_url": _primary_photo_url(item),
            }
            for item in items
        ]
    }

    return JsonResponse(payload)

@require_http_methods(["GET", "POST"])
def add_item_api(request, inventory_id):
    """API endpoint for adding a new item to an inventory"""
    try:
        authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        current_user = request.user
        # Get the inventory and check ownership
        inventory = get_object_or_404(Inventory, public_id=inventory_id, archived_at__isnull=True,)

        if inventory.owner != current_user:
            return JsonResponse(
                {'success': False, 'error': 'You can only add items to your own inventory.'},
                status=403
            )
        
        if request.method == 'GET':
            categories = Category.objects.filter(
                inventory=inventory,
                archived_at__isnull=True,
            ).values('id', 'name') # Make sure to grab id and name

            return JsonResponse({
                'success': True,
                'inventory': {
                    'public_id': inventory.public_id,
                    'name': inventory.name,
                },
                'categories': list(categories),
                'locations': _location_options(inventory),
            })
        
        if request.method == 'POST':
            return _save_item_form_response(request, inventory)
    
    except Http404:
        return JsonResponse({
            'success': False,
            'error': 'Not found.',
        }, status=404)
    except ValidationError as error:
        return _field_validation_response(error)
    except OperationalError as error:
        return _inventory_busy_response(error)
    except Exception as e:
        return JsonResponse({
            'success': False,
            'error': str(e),
        }, status=500)

@require_http_methods(["GET", "POST", "DELETE"])
def edit_item_api(request, item_id):
    """API endpoint for editing an existing item"""
    try:
        authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        # Exclude archived items and items in archived inventories.
        # Items the user archived can still be viewed, edited and deleted.
        visible = Q(archived_at__isnull=True) | Q(is_archived=True)

        item = get_object_or_404(
            Item,
            visible,
            public_id=item_id,
            inventory__archived_at__isnull=True,
        )
        current_user = request.user
        if item.inventory.owner != current_user:
            return JsonResponse(
                {'success': False, 'error': 'You can only edit items in your own inventory.'},
                status=403
            )
        
        if request.method == 'GET':
            # Return item data and available categories
            categories = Category.objects.filter(
                inventory=item.inventory,
                archived_at__isnull=True,
            ).values('id', 'public_id', 'name')
            
            return JsonResponse({
                'success': True,
                'item': {
                    'public_id': str(item.public_id),
                    'name': item.name,
                    'inventory_id': str(item.inventory.public_id),  # <--- Add this line here!
                    'category_id': item.category.id if item.category else None,
                    'location_id': str(item.location.public_id) if item.location_id else None,
                    'location': item.location.path if item.location_id else None,
                    'description': item.description,
                    'brand': item.brand,
                    'model_number': item.model_number,
                    'serial_number': item.serial_number,
                    'condition': item.condition,
                    'quantity': item.quantity,
                    'purchase_date': item.purchase_date.isoformat() if item.purchase_date else None,
                    'purchase_amount': str(item.purchase_amount) if item.purchase_amount is not None else None,
                    'manual_value': str(item.manual_value) if item.manual_value is not None else None,
                    'current_estimated_amount': str(item.current_estimated_amount) if item.current_estimated_amount is not None else None,
                    'effective_value': str(item.effective_value) if item.effective_value is not None else None,
                    'effective_value_source': item.effective_value_source,
                    'notes': item.notes,
                },
                'categories': list(categories),
                'locations': _location_options(item.inventory),
            })
        
        if request.method == 'POST':
            return _save_item_form_response(request, item.inventory, item)

        if request.method == 'DELETE':
            # Deleting an archived item turns it into a deleted one.
            item.is_archived = False
            if item.archived_at is None:
                item.archived_at = timezone.now()
            item.save(update_fields=['is_archived', 'archived_at', 'updated_at'])
            return JsonResponse({
                'success': True,
                'message': f"Item '{item.name}' was deleted successfully.",
            })
    
    except Http404:
        return JsonResponse({
            'success': False,
            'error': 'Not found.',
        }, status=404)
    except ValidationError as error:
        return _field_validation_response(error)
    except OperationalError as error:
        return _inventory_busy_response(error)
    except Exception as e:
        return JsonResponse({
            'success': False,
            'error': str(e),
        }, status=500)

def _set_item_archived(request, item_id, archive):
    """Archive or restore an item without reviving an invalid location link."""
    try:
        authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)

    try:
        with transaction.atomic():
            # Location archival uses this same owner lock. A simultaneous restore
            # must not leave an active item pointing at an archived location.
            _lock_inventory_owner(request.user)
            items = Item.objects.select_related("inventory", "location").filter(
                public_id=item_id,
                inventory__archived_at__isnull=True,
            )
            if archive:
                item = items.filter(archived_at__isnull=True).first()
            else:
                item = items.filter(is_archived=True).first()

            if item is None:
                return JsonResponse({"success": False, "error": "Item not found."}, status=404)
            if item.inventory.owner != request.user:
                return JsonResponse(
                    {"success": False, "error": "You can only change items in your own inventory."},
                    status=403,
                )
            if not archive and item.location_id and (
                item.location.inventory_id != item.inventory_id
                or item.location.archived_at is not None
            ):
                raise ValidationError({
                    "location": "Choose an active location in this inventory or unassign the item before restoring it."
                })

            item.is_archived = archive
            item.archived_at = timezone.now() if archive else None
            item.save(update_fields=["is_archived", "archived_at", "updated_at"])

        return JsonResponse({
            "success": True,
            "message": f"Item '{item.name}' was {'archived' if archive else 'restored'}.",
        })
    except ValidationError as error:
        return _field_validation_response(error)
    except OperationalError as error:
        return _inventory_busy_response(error)


@require_POST
def item_archive_api(request, item_id):
    """Move an item into the user's archive."""
    return _set_item_archived(request, item_id, archive=True)


@require_POST
def item_restore_api(request, item_id):
    """Move an archived item back into the active inventory."""
    return _set_item_archived(request, item_id, archive=False)


@require_http_methods(["GET"])
def inventory_detail_api(request, inventory_id):
    """API endpoint for getting all items in an inventory"""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        current_user = request.user
        inventory = get_object_or_404(Inventory, public_id=inventory_id, archived_at__isnull=True,)        
        if inventory.owner != current_user:
            return JsonResponse(
                {'success': False, 'error': 'You don\'t have access to this inventory.'},
                status=403
            )
        
        if request.GET.get('archived') == 'true':
            # Only items the user archived, not ones they deleted.
            items = inventory.items.filter(is_archived=True)
        else:
            items = inventory.items.filter(archived_at__isnull=True)

        items = items.select_related(
            'category', 'location'
        ).order_by('-updated_at')

        items = _filter_items_by_location(
            items,
            inventory,
            request.GET.get('location'),
        )

        items_data = []
        for item in items:
            primary_photo = item.attachments.filter(
                file_type='photo',
                archived_at__isnull=True
            ).order_by('-is_primary', '-uploaded_at').first()

            items_data.append({
                'public_id': str(item.public_id),
                'name': item.name,
                'category': item.category.name if item.category else 'Uncategorized',
                'location': item.location.path if item.location else None,
                'location_id': str(item.location.public_id) if item.location_id else None,
                'condition': item.get_condition_display(),
                'purchase_amount': str(item.purchase_amount) if item.purchase_amount is not None else None,
                'current_estimated_amount': str(item.current_estimated_amount) if item.current_estimated_amount is not None else None,
                'manual_value': str(item.manual_value) if item.manual_value is not None else None,
                'effective_value': str(item.effective_value) if item.effective_value is not None else None,
                'effective_value_source': item.effective_value_source,
                'primary_photo_url': _attachment_file_url(primary_photo) if primary_photo and primary_photo.file else None,
            })

        return JsonResponse({
            'success': True,
            'inventory': {
                'public_id': str(inventory.public_id),
                'name': inventory.name,
                'description': inventory.description,
            },
            'items': items_data,
        })
    
    except Http404:
        return JsonResponse({
            'success': False,
            'error': 'Not found.',
        }, status=404)
    except ValidationError as error:
        return _field_validation_response(error)
    except Exception as e:
        return JsonResponse({
            'success': False,
            'error': str(e),
        }, status=500)

@require_http_methods(["GET"])
def item_detail_api(request, item_id):
    """API endpoint for getting a single item's details."""

    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    try:
        item = get_object_or_404(
            Item.objects.select_related(
                "inventory",
                "category",
                "location",
            ),
            Q(archived_at__isnull=True) | Q(is_archived=True),
            public_id=item_id,
            inventory__owner=request.user,
            inventory__archived_at__isnull=True,
        )

        return JsonResponse(
            {
                "success": True,
                "item": {
                    "public_id": str(item.public_id),
                    "name": item.name,
                    "category": (
                        item.category.name
                        if item.category
                        else "Uncategorized"
                    ),
                    "location": (
                        item.location.path
                        if item.location
                        else None
                    ),
                    "location_id": str(item.location.public_id) if item.location_id else None,
                    "description": item.description,
                    "brand": item.brand,
                    "model_number": item.model_number,
                    "serial_number": item.serial_number,
                    "condition": item.get_condition_display(),
                    "condition_code": item.condition,
                    "quantity": item.quantity,
                    "purchase_date": (
                        item.purchase_date.isoformat()
                        if item.purchase_date
                        else None
                    ),
                    "purchase_amount": (
                        str(item.purchase_amount)
                        if item.purchase_amount is not None
                        else None
                    ),
                    "current_estimated_amount": (
                        str(item.current_estimated_amount)
                        if item.current_estimated_amount is not None
                        else None
                    ),
                    "manual_value": (
                        str(item.manual_value)
                        if item.manual_value is not None
                        else None
                    ),
                    "effective_value": (
                        str(item.effective_value)
                        if item.effective_value is not None
                        else None
                    ),
                    "effective_value_source": item.effective_value_source,
                    "valuation_date": (
                        item.valuation_date.isoformat()
                        if item.valuation_date
                        else None
                    ),
                    "notes": item.notes,
                    "created_at": item.created_at.isoformat(),
                    "updated_at": item.updated_at.isoformat(),
                },
                "inventory": {
                    "public_id": str(
                        item.inventory.public_id
                    ),
                    "name": item.inventory.name,
                },
            }
        )

    except Http404:
        return JsonResponse(
            {
                "success": False,
                "error": "Item not found.",
            },
            status=404,
        )

@require_http_methods(["GET", "POST"])
def item_attachments_api(request, item_id):
    """API endpoint to list or upload attachments for an item."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    # Archived items keep their attachments editable.
    item_visible = Q(archived_at__isnull=True) | Q(is_archived=True)

    item = Item.objects.filter(
        item_visible,
        public_id=item_id,
        inventory__archived_at__isnull=True,
    ).first()
    if item is None:
        return JsonResponse({"success": False, "error": "Item not found."}, status=404)
    if item.inventory.owner != request.user:
        return JsonResponse({"success": False, "error": "Access denied."}, status=403)

    if request.method == "GET":
        attachments = item.attachments.filter(archived_at__isnull=True).order_by("-uploaded_at")
        return JsonResponse({
            "success": True,
            "attachments": [
                {
                    "public_id": str(att.public_id),
                    "file_type": att.file_type,
                    "file_url": _attachment_file_url(att) if att.file else "",
                    "original_filename": att.original_filename,
                    "file_size": att.file_size,
                    "is_primary": att.is_primary,
                    "uploaded_at": att.uploaded_at.isoformat(),
                }
                for att in attachments
            ]
        })

    if request.method == "POST":
        uploaded_file = request.FILES.get("file")
        file_type = request.POST.get("file_type", "photo")

        if not uploaded_file:
            return JsonResponse({"success": False, "error": "No file uploaded."}, status=400)

        if file_type not in AttachmentType.values:
            return JsonResponse({"success": False, "error": "Invalid file type."}, status=400)

        attachment = Attachment.objects.create(
            item=item,
            file=uploaded_file,
            file_type=file_type,
            original_filename=uploaded_file.name,
            mime_type=getattr(uploaded_file, "content_type", ""),
            file_size=uploaded_file.size,
            is_primary=(file_type == "photo" and not item.attachments.filter(file_type="photo", archived_at__isnull=True).exists()),
        )

        return JsonResponse({
            "success": True,
            "message": "File uploaded successfully.",
            "attachment": {
                "public_id": str(attachment.public_id),
                "file_type": attachment.file_type,
                "file_url": _attachment_file_url(attachment),
                "original_filename": attachment.original_filename,
            }
        }, status=201)


def _attachment_content_type(header):
    """Only common raster images and PDFs are eligible for inline display.

    Inspect bytes instead of trusting the uploaded filename or MIME metadata.
    HTML, SVG and other formats remain ordinary downloads.
    """
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if header.startswith(b"%PDF-"):
        return "application/pdf"
    return "application/octet-stream"


@require_http_methods(["GET", "HEAD"])
def attachment_file_api(request, attachment_id):
    """Serve an owned attachment while respecting all three archive levels."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    attachment = Attachment.objects.filter(
        Q(item__archived_at__isnull=True) | Q(item__is_archived=True),
        public_id=attachment_id,
        item__inventory__owner=request.user,
        archived_at__isnull=True,
        item__inventory__archived_at__isnull=True,
    ).first()
    if attachment is None or not attachment.file:
        return JsonResponse({"error": "Attachment not found."}, status=404)

    try:
        opened_file = attachment.file.open("rb")
        content_type = _attachment_content_type(opened_file.read(16))
        opened_file.seek(0)
    except (OSError, ValueError):
        attachment.file.close()
        return JsonResponse({"error": "File not found."}, status=404)

    response = FileResponse(
        opened_file,
        content_type=content_type,
        as_attachment=(content_type == "application/octet-stream"),
        filename=attachment.original_filename or attachment.file.name.rsplit("/", 1)[-1],
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@require_http_methods(["DELETE"])
def attachment_detail_api(request, attachment_id):
    """API endpoint to delete/archive an attachment."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    attachment = Attachment.objects.filter(
        Q(item__archived_at__isnull=True) | Q(item__is_archived=True),
        public_id=attachment_id,
        archived_at__isnull=True,
        item__inventory__archived_at__isnull=True,
    ).first()
    if attachment is None:
        return JsonResponse({"success": False, "error": "Attachment not found."}, status=404)
    if attachment.item.inventory.owner != request.user:
        return JsonResponse({"success": False, "error": "Access denied."}, status=403)

    was_cover = attachment.is_primary
    attachment.archived_at = timezone.now()
    attachment.is_primary = False
    attachment.save(update_fields=["archived_at", "is_primary"])
    
    if was_cover and attachment.file_type == "photo":
        # Deleting the cover photo promotes the newest remaining photo.
        replacement = attachment.item.attachments.filter(
            file_type="photo",
            archived_at__isnull=True,
        ).order_by("-uploaded_at").first()
        if replacement is not None:
            replacement.is_primary = True
            replacement.save(update_fields=["is_primary"])
    
    return JsonResponse({"success": True, "message": "Attachment deleted successfully."})
    
    
@require_POST
def attachment_primary_api(request, attachment_id):
    """Make one photo the cover photo of its item."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)
    
    attachment = Attachment.objects.filter(
        Q(item__archived_at__isnull=True) | Q(item__is_archived=True),
        public_id=attachment_id,
        archived_at__isnull=True,
        item__inventory__archived_at__isnull=True,
    ).select_related("item__inventory").first()
    if attachment is None:
        return JsonResponse({"success": False, "error": "Attachment not found."}, status=404)
    if attachment.item.inventory.owner != request.user:
        return JsonResponse({"success": False, "error": "Access denied."}, status=403)
    if attachment.file_type != "photo":
        return JsonResponse(
            {"success": False, "error": "Only photos can be the cover photo."},
            status=400,
        )
    
    with transaction.atomic():
        Attachment.objects.filter(
            item=attachment.item,
            is_primary=True,
        ).exclude(pk=attachment.pk).update(is_primary=False)
        if not attachment.is_primary:
            attachment.is_primary = True
            attachment.save(update_fields=["is_primary"])
    
    return JsonResponse({
        "success": True,
        "message": "Cover photo updated.",
        "attachment": {"public_id": str(attachment.public_id), "is_primary": True},
    })

@require_GET
def ebay_category_suggestions_api(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    mode = request.GET.get("mode")
    query = request.GET.get("q", "").strip()
    if mode != "common" and not query:
        return JsonResponse({"error": "Enter a product type."}, status=400)

    try:
        if mode == "common":
            choices = get_common_ebay_categories()
        elif mode == "browse":
            choices = search_ebay_category_catalog(query)
        else:
            choices = suggest_ebay_categories(query)
    except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError):
        return JsonResponse({"error": "Unable to load eBay categories."}, status=502)

    return JsonResponse({"categories": choices})

@transaction.atomic
def _save_valuation_preview(*, item, user, result, results_found, snapshot):
    valuation_run = None
    if result["estimate"] is not None:
            valuation_run = ValuationRun.objects.create(
                item=item,
                requested_by=user,
                valuation_type="automated",
                status="success",
                estimated_amount=Decimal(str(result["estimate"])),
                currency="USD",
                range_low=(
                    Decimal(str(result["low"]))
                    if result.get("low") is not None
                    else None
                ),
                range_high=(
                    Decimal(str(result["high"]))
                    if result.get("high") is not None
                    else None
                ),
                sample_count=result["n"],
                algorithm_version="poc_v1",
                input_snapshot=snapshot,
                started_at=timezone.now(),
                completed_at=timezone.now(),
            )
            source_result = ValuationSourceResult.objects.create(
            valuation_run=valuation_run,
            source="ebay",
            status="success",
            results_found=results_found,
            results_used=result["n"],
            source_estimate=Decimal(str(result["estimate"])),
            currency="USD",
            )
    
            for listing in result["comparables"]:
                ComparableListing.objects.create(
                source_result=source_result,
                external_listing_id=listing.listing_id,
                url=listing.url,
                title=listing.title,
                price=listing.price,
                currency="USD",
                condition_normalized=listing.condition or "",
                included_in_estimate=True,
                metadata={
                    "seller_username": listing.seller_username,
                    "image_url": listing.image_url,
                },
            )
    return valuation_run

def _valuation_preview_response(item, query, result, valuation_run):
      return JsonResponse({
            "item_id": str(item.public_id),
            "item_name": item.name,
            "query": query,
            "estimate": result["estimate"],
            "range_low": result.get("low"),
            "range_high": result.get("high"),
            "comparables": [
                {
                    "title": listing.title,
                    "price": float(listing.price),
                    "url": listing.url,
                    "listing_id": listing.listing_id,
                    "condition": listing.condition or "",
                }
                for listing in result["comparables"]
            ],
            "sample_count": result["n"],
            "confidence": result["confidence"],
            "source": "ebay",
            "currency": "USD",
            "valuation_run_id": (
                str(valuation_run.public_id)
                if valuation_run is not None
                else None
            ),
            "message": result.get("message"),
        })

@require_POST
def item_valuation_api(request, item_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)
    item = Item.objects.filter(
        public_id=item_id,
        inventory__owner=request.user,
        archived_at__isnull=True,
        inventory__archived_at__isnull=True,
    ).first()
    if item is None:
        return JsonResponse({"error": "Item not found."}, status=404)
    query = " ".join(
        part.strip()
        for part in [item.name, item.brand, item.model_number]
        if part and part.strip()
    )
    search_parts = [item.name.strip()]
    for part in (item.brand, item.model_number):
        part = (part or "").strip()
        search_text = " ".join(" ".join(search_parts).casefold().split())
        part_text = " ".join(part.casefold().split())
        if part_text and f" {part_text} " not in f" {search_text} ":
            search_parts.append(part)
    search_query = " ".join(search_parts).strip()
    condition = (
        "new"
        if item.condition == "new"
        else "used"
    )
    category_id = request.GET.get("ebay_category_id", "").strip()
    if category_id and (not category_id.isascii() or not category_id.isdecimal()):
        return JsonResponse({"error": "Invalid eBay category ID."}, status=400)
    category_label = request.GET.get("ebay_category_label", "").strip()[:300]
    try: 
        rows = search_ebay(search_query, category_id=category_id or None)
        result = estimate(
            rows,
            search_query,
            want_condition=condition,
            item_name=item.name,
            brand=item.brand,
            model_number=item.model_number,
        )
    # ValueError / KeyError: eBay answered, but not with the listing JSON we expect.
    except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError):
        return JsonResponse({"error": "Unable to retrieve eBay listings"}, status=502,)
    
    name = f" {normalize_title(item.name)} "
    brand = (item.brand or "").strip()
    if (
        result["estimate"] is None
        and category_id == "38208"
        and condition == "used"
        and not (item.model_number or "").strip()
        and brand
        and (" sectional " in name or " l shaped " in name)
    ):
        fallback_query = f"{brand} sectional sofa"
        try:
            fallback_rows = search_ebay(fallback_query, category_id=category_id)
        except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError):
            pass  # Keep the original result if the retry fails.
        else:
            selected = select_sectional_fallback(
                fallback_rows, item_name=item.name, brand=brand, want_condition=condition,
            )
            fallback = summarize_comparables(selected, fallback_query, want_condition=condition)
            if fallback["estimate"] is not None:
                rows = fallback_rows
                result = fallback
                result["matching_method"] = "sectional_fallback"
                result["message"] = f"Broader match: used {brand} sectionals."
    if (
        settings.VALUATION_ML_FALLBACK_ENABLED
        and result["estimate"] is None
        and condition == "used"
        and category_id
        and brand
        and (item.model_number or "").strip()
    ):
        try:
            selected = select_ml_comparables(rows, item.name, condition)
            ml_result = summarize_comparables(
                selected, search_query, want_condition=condition
            )
            if ml_result["estimate"] is not None:
                ml_result["model_version"] = load_comparable_model()["model_version"]
        except Exception:
            logging.getLogger(__name__).exception("ML valuation fallback failed")
        else:
            if ml_result["estimate"] is not None:
                result = ml_result
                result["matching_method"] = "ml_fallback"
                result["message"] = (
                    "Estimate uses ML-assisted matching. Review the listings before accepting."
                )
            elif ml_result["n"] > result["n"]:
                result = ml_result

    valuation_run = _save_valuation_preview(
        item=item,
        user=request.user,
        result=result,
        results_found=len(rows),
        snapshot={
            "query": query,
            "condition": condition,
            "source": "ebay",
            "confidence": result["confidence"],
            "ebay_category_id": category_id or None,
            "ebay_category_label": (category_label or None) if category_id else None,
            "matching_method": result.get("matching_method", "rules"),
            "model_version": result.get("model_version"),
        },
    )
    return _valuation_preview_response(item, query, result, valuation_run)

def _recalculate_valuation_preview(valuation_run, excluded_ids):
    saved_listings = ComparableListing.objects.filter(
        source_result__valuation_run=valuation_run,
        included_in_estimate=True,
        price__isnull=False,
    ).exclude(external_listing_id__in=excluded_ids).order_by("pk")

    rows = [
        Listing(
            title=listing.title,
            price=listing.price,
            condition=listing.condition_normalized,
            listing_id=listing.external_listing_id,
            url=listing.url,
            seller_username=listing.metadata.get("seller_username", ""),
            image_url=listing.metadata.get("image_url", ""),
        )
        for listing in saved_listings
    ]

    snapshot = valuation_run.input_snapshot
    return summarize_comparables(
        rows,
        snapshot.get("query", valuation_run.item.name),
        want_condition=snapshot.get("condition", "used"),
    )

@require_POST
def exclude_valuation_comparable_api(request, item_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        run_id = UUID(request.POST.get("valuation_run_id", ""))
    except ValueError:
        return JsonResponse({"error": "Invalid valuation run ID."}, status=400)

    run = ValuationRun.objects.select_related("item").filter(
        public_id=run_id,
        item__public_id=item_id,
        item__inventory__owner=request.user,
        item__archived_at__isnull=True,
        item__inventory__archived_at__isnull=True,
        status="success",
    ).first()
    if run is None:
        return JsonResponse({"error": "Valuation not found."}, status=404)

    listing_id = request.POST.get("listing_id", "").strip()
    listings = ComparableListing.objects.filter(
        source_result__valuation_run=run,
        included_in_estimate=True,
    )
    if not listing_id or not listings.filter(external_listing_id=listing_id).exists():
        return JsonResponse({"error": "Listing is not part of this valuation."}, status=400)

    result = _recalculate_valuation_preview(run, {listing_id})
    snapshot = {
        **run.input_snapshot,
        "confidence": result["confidence"],
        "parent_valuation_run_id": str(run.public_id),
        "excluded_listing_id": listing_id,
    }
    revised = _save_valuation_preview(
        item=run.item,
        user=request.user,
        result=result,
        results_found=listings.count(),
        snapshot=snapshot,
    )
    return _valuation_preview_response(
        run.item, snapshot.get("query", run.item.name), result, revised,
    )

@require_GET
def item_valuation_history_api(request, item_id):
    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    item = Item.objects.filter(
        public_id=item_id,
        inventory__owner=request.user,
        archived_at__isnull=True,
        inventory__archived_at__isnull=True,
    ).first()
    if item is None:
        return JsonResponse({"error": "Item not found."}, status=404)

    runs = (
        ValuationRun.objects
        .filter(item=item)
        .order_by("-requested_at")
    )

    history = []

    for run in runs:
        comparables = []
        for source in run.source_results.all():
            for listing in source.comparable_listings.all():
                comparables.append({
                    "title": listing.title,
                    "price": float(listing.price) if listing.price is not None else None,
                    "url": listing.url,
                    "listing_id": listing.external_listing_id,
                    "condition": listing.condition_normalized,
                })
        history.append({
            "valuation_run_id": str(run.public_id),
            "estimate": (
                float(run.estimated_amount)
                if run.estimated_amount is not None
                else None
            ),
            "range_low": (
                float(run.range_low)
                if run.range_low is not None
                else None
            ),
            "range_high": (
                float(run.range_high)
                if run.range_high is not None
                else None
            ),
            "sample_count": run.sample_count,
            "status": run.status,
            "requested_at": run.requested_at.isoformat(),
            "comparables": comparables,
        })

    return JsonResponse({
        "item_id": str(item.public_id),
        "item_name": item.name,
        "history": history,
    })

@require_POST
def accept_valuation_api(request, item_id):
    try:
        authenticated = request.user.is_authenticated
    except OperationalError as error:
        return _inventory_busy_response(error)
    if not authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    try:
        data = json.loads(request.body)
        run_id = data.get("valuation_run_id")
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return JsonResponse(
            {"error": "Invalid JSON request."},
            status=400,
        )

    if not run_id:
        return JsonResponse(
            {"error": "valuation_run_id is required."},
            status=400,
        )

    try:
        run_id = UUID(str(run_id))
    except ValueError:
        return JsonResponse(
            {"error": "Invalid valuation_run_id."},
            status=400,
        )

    try:
        with transaction.atomic():
            # Match item-form writes and inventory archive: re-read only after
            # taking the owner lock so acceptance does not use stale values.
            _lock_inventory_owner(request.user)
            item = Item.objects.filter(
                public_id=item_id,
                inventory__owner=request.user,
                inventory__archived_at__isnull=True,
                archived_at__isnull=True,
            ).first()

            if item is None:
                return JsonResponse({"error": "Item not found."}, status=404)

            valuation_run = ValuationRun.objects.filter(
                public_id=run_id,
                item=item,
                status="success",
            ).first()

            if valuation_run is None:
                return JsonResponse({"error": "Valuation not found."}, status=404)

            if valuation_run.estimated_amount is None:
                return JsonResponse(
                    {"error": "This valuation has no estimate."},
                    status=400,
                )

            if item.accepted_valuation_run_id != valuation_run.pk or item.manual_value is not None:
                item.valuation_undo_snapshot = {
                    "current_estimated_amount": (
                        str(item.current_estimated_amount)
                        if item.current_estimated_amount is not None else None
                    ),
                    "manual_value": (
                        str(item.manual_value) if item.manual_value is not None else None
                    ),
                    "valuation_date": (
                        item.valuation_date.isoformat() if item.valuation_date else None
                    ),
                    "accepted_valuation_run_id": item.accepted_valuation_run_id,
                }
            # Accept is an explicit choice to use this estimate instead of the
            # previous manual override, including defaults saved by older clients.
            item.current_estimated_amount = valuation_run.estimated_amount
            item.accepted_valuation_run = valuation_run
            item.manual_value = None
            item.valuation_date = timezone.now()
            item.save(
                update_fields=[
                    "current_estimated_amount",
                    "accepted_valuation_run",
                    "manual_value",
                    "valuation_date",
                    "updated_at",
                    "valuation_undo_snapshot",
                ]
            )

            return JsonResponse({
                "success": True,
                "item_id": str(item.public_id),
                "estimated_value": float(item.effective_value),
                "effective_value": str(item.effective_value),
                "effective_value_source": item.effective_value_source,
                "manual_value": None,
                "valuation_run_id": str(valuation_run.public_id),
                "accepted_ebay_category": valuation_run.input_snapshot.get("ebay_category_label"),
                "undo_valuation_run_id": (
                    str(valuation_run.public_id)
                    if item.valuation_undo_snapshot is not None
                    else None
                ),
                "valuation_date": item.valuation_date.isoformat(),
            })
    except OperationalError as error:
        return _inventory_busy_response(error)

@require_POST
def undo_valuation_api(request, item_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)

    try:
        with transaction.atomic():
            _lock_inventory_owner(request.user)
            item = Item.objects.filter(
                public_id=item_id,
                inventory__owner=request.user,
                archived_at__isnull=True,
                inventory__archived_at__isnull=True,
            ).first()

            if item is None:
                return JsonResponse({"error": "Item not found."}, status=404)

            snapshot = item.valuation_undo_snapshot
            run = item.accepted_valuation_run
            expected_run_id = request.POST.get("valuation_run_id")
            if (
                snapshot is None
                or run is None
                or str(run.public_id) != expected_run_id
                or item.manual_value is not None
            ):
                return JsonResponse(
                    {"error": "This valuation can no longer be undone."},
                    status=409,
                )

            item.current_estimated_amount = snapshot["current_estimated_amount"]
            item.manual_value = snapshot["manual_value"]
            item.valuation_date = parse_datetime(snapshot["valuation_date"]) if snapshot["valuation_date"] else None
            item.accepted_valuation_run = item.valuation_runs.filter(
                pk=snapshot["accepted_valuation_run_id"]
            ).first()
            item.valuation_undo_snapshot = None
            item.save(update_fields=[
                "current_estimated_amount", "manual_value", "valuation_date",
                "accepted_valuation_run", "valuation_undo_snapshot", "updated_at",
            ])
            return JsonResponse({"success": True})
    except OperationalError as error:
        return _inventory_busy_response(error)
    
def category_payload(category):
    items = list(
        category.items.filter(archived_at__isnull=True).order_by("-updated_at")
    )

    total_value = sum(
        (item.effective_value if item.effective_value is not None else Decimal("0.00"))
        for item in items
    )

    latest_item_update = items[0].updated_at if items else None

    updated_at = category.updated_at

    if latest_item_update is not None and latest_item_update > updated_at:
        updated_at = latest_item_update

    return {
        "public_id": str(category.public_id),
        "name": category.name,
        "description": category.description,
        "item_count": len(items),
        "total_value": float(total_value),
        "updated_at": updated_at.isoformat(),
    }


@require_http_methods(["GET", "POST"])
def category_list_api(request, inventory_id):
    """
    GET:
        Return all active categories for one inventory.

    POST:
        Create a new category in that inventory.
    """

    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    inventory = get_object_or_404(
        Inventory,
        public_id=inventory_id,
        archived_at__isnull=True,
    )

    if inventory.owner != request.user:
        return JsonResponse(
            {
                "success": False,
                "error": ("You can only manage categories " "for your own inventory."),
            },
            status=403,
        )

    if request.method == "GET":

        categories = Category.objects.filter(
            inventory=inventory,
            archived_at__isnull=True,
        ).order_by("name")

        return JsonResponse(
            {
                "success": True,
                "inventory": {
                    "public_id": str(inventory.public_id),
                    "name": inventory.name,
                },
                "categories": [category_payload(category) for category in categories],
            }
        )

    try:
        payload = json.loads(request.body or b"{}")
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return JsonResponse(
            {
                "success": False,
                "error": "Invalid request body.",
            },
            status=400,
        )

    if not isinstance(payload, dict):
        return JsonResponse({"success": False, "error": "Expected a JSON object."}, status=400)

    name = str(payload.get("name", "")).strip()

    description = str(payload.get("description", "")).strip()

    if not name:
        return JsonResponse(
            {
                "success": False,
                "errors": {
                    "name": "Category name is required.",
                },
            },
            status=400,
        )

    category = Category(
        inventory=inventory,
        name=name,
        description=description,
    )

    try:
        category.full_clean()
        category.save()

    except ValidationError as error:

        errors = (
            error.message_dict
            if hasattr(error, "message_dict")
            else {"category": error.messages}
        )

        return JsonResponse(
            {
                "success": False,
                "errors": errors,
            },
            status=400,
        )

    return JsonResponse(
        {
            "success": True,
            "category": category_payload(category),
        },
        status=201,
    )


@require_http_methods(["GET", "PUT", "DELETE"])
def category_detail_api(
    request,
    category_id,
):
    """
    GET:
        Return one category.

    PUT:
        Update its name / description.

    DELETE:
        Archive the category and move its
        active items to Uncategorized.
    """

    if not request.user.is_authenticated:
        return JsonResponse(
            {"error": "Authentication required."},
            status=401,
        )

    category = get_object_or_404(
        Category,
        public_id=category_id,
        inventory__archived_at__isnull=True,
        archived_at__isnull=True,
    )

    if category.inventory.owner != request.user:

        return JsonResponse(
            {
                "success": False,
                "error": ("You can only manage categories " "for your own inventory."),
            },
            status=403,
        )

    if request.method == "GET":

        return JsonResponse(
            {
                "success": True,
                "category": category_payload(category),
            }
        )

    if request.method == "DELETE":

        affected_items = category.items.filter(archived_at__isnull=True).count()

        category.items.filter(archived_at__isnull=True).update(category=None)

        category.archived_at = timezone.now()

        category.save(
            update_fields=[
                "archived_at",
                "updated_at",
            ]
        )

        return JsonResponse(
            {
                "success": True,
                "message": (f'Category "{category.name}" ' "was deleted."),
                "items_uncategorized": (affected_items),
            }
        )

    try:
        payload = json.loads(request.body or b"{}")
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return JsonResponse(
            {
                "success": False,
                "error": "Invalid request body.",
            },
            status=400,
        )

    if not isinstance(payload, dict):
        return JsonResponse({"success": False, "error": "Expected a JSON object."}, status=400)

    name = str(
        payload.get(
            "name",
            category.name,
        )
    ).strip()

    description = str(
        payload.get(
            "description",
            category.description,
        )
    ).strip()

    if not name:

        return JsonResponse(
            {
                "success": False,
                "errors": {
                    "name": ("Category name " "is required."),
                },
            },
            status=400,
        )

    category.name = name
    category.description = description

    try:
        category.full_clean()
        category.save()

    except ValidationError as error:

        errors = (
            error.message_dict
            if hasattr(error, "message_dict")
            else {"category": error.messages}
        )

        return JsonResponse(
            {
                "success": False,
                "errors": errors,
            },
            status=400,
        )

    return JsonResponse(
        {
            "success": True,
            "category": category_payload(category),
        }
    )
