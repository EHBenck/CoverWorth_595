"""Build repeatable, clearly labeled sample data for local CoverWorth demos.

Usage: python backend/manage.py seed_demo [--reset]
The command never contacts eBay or writes to another user's inventories.
"""

import os
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, connection, transaction
from django.utils.timezone import localdate, now

from myapp.management.demo_inventory_data import DEMO_INVENTORIES
from myapp.models import (
    Attachment,
    AttachmentType,
    Category,
    Inventory,
    InventoryValueSnapshot,
    Item,
    ItemCondition,
    Location,
    ValuationRun,
    ValuationStatus,
    ValuationType,
)

DEMO_USERNAME = "coverworth_demo"
DEMO_EMAIL = "demo@coverworth.example"

PHOTO_DIR = Path(__file__).resolve().parents[1] / "demo_photos"


def demo_id(*parts):
    """Generate a stable, namespaced public UUID for a demo-only record."""
    return uuid5(NAMESPACE_URL, "coverworth-595/demo/v1/" + "/".join(parts))


def upsert_scoped(model, public_id, relation_name, parent, values):
    """Create/update a demo record without transferring another owner's data."""
    data = {relation_name: parent, **values}
    obj, created = model.objects.get_or_create(public_id=public_id, defaults=data)
    if not created:
        if getattr(obj, f"{relation_name}_id") != parent.pk:
            raise CommandError(
                f"Refusing to repurpose {model.__name__} {public_id}: "
                f"it belongs to a different {relation_name}."
            )
        changed = []
        for field, value in values.items():
            if getattr(obj, field) != value:
                setattr(obj, field, value)
                changed.append(field)
        if changed:
            if hasattr(obj, "updated_at"):
                changed.append("updated_at")
            obj.full_clean()
            obj.save(update_fields=changed)
    return obj


def photo_keys(item_data):
    key = item_data["key"]
    return (key, f"{key}-alternate") if item_data.get("alternate_photo") else (key,)


def seed_photo(item, slug, key):
    """Attach a bundled sample image using the normal private media storage."""
    source = PHOTO_DIR / f"{slug}-{key}.jpg"
    storage_name = f"demo_inventory_photos/{source.name}"
    photo_id = demo_id("photo", slug, key)
    storage = Attachment._meta.get_field("file").storage

    primary_exists = item.attachments.filter(
        file_type=AttachmentType.PHOTO,
        is_primary=True,
        archived_at__isnull=True,
    ).exclude(public_id=photo_id).exists()
    if not storage.exists(storage_name):
        with source.open("rb") as image:
            storage_name = storage.save(storage_name, File(image))

    upsert_scoped(
        Attachment, photo_id, "item", item,
        {
            "file": storage_name,
            "file_type": AttachmentType.PHOTO,
            "original_filename": source.name,
            "mime_type": "image/jpeg",
            "file_size": source.stat().st_size,
            "is_primary": not primary_exists,
            "archived_at": None,
        },
    )


class Command(BaseCommand):
    help = "Seed or restore reproducible sample inventories, items, and valuations for local demos."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true",
            help="Delete and recreate ONLY the three named demo inventories (including their contents).",
        )
        parser.add_argument(
            "--allow-remote-db", action="store_true",
            help="Explicitly allow a development PostgreSQL database; never allowed with DEBUG=False.",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Demo seeding requires DEBUG=True; refusing to modify production data.")
        if connection.vendor != "sqlite" and not options["allow_remote_db"]:
            raise CommandError(
                "Demo seeding defaults to local SQLite. For an isolated development "
                "PostgreSQL database, explicitly pass --allow-remote-db."
            )

        if any(
            not (PHOTO_DIR / f"{spec['slug']}-{key}.jpg").is_file()
            for spec in DEMO_INVENTORIES
            for item in spec["items"]
            for key in photo_keys(item)
        ):
            raise CommandError("One or more bundled demo photos are missing.")

        today = localdate()
        last_month_end = today.replace(day=1) - timedelta(days=1)
        valuation_timestamp = datetime.combine(
            today.replace(day=1), datetime.min.time(), tzinfo=timezone.utc,
        )
        archived_timestamp = valuation_timestamp - timedelta(days=7)
        password = os.environ.get("COVERWORTH_DEMO_PASSWORD", "").strip()
        if password:
            try:
                validate_password(password)
            except ValidationError as exc:
                raise CommandError("COVERWORTH_DEMO_PASSWORD: " + " ".join(exc.messages)) from exc

        try:
            with transaction.atomic():
                User = get_user_model()
                user = User.objects.filter(username=DEMO_USERNAME).first()
                if user is not None:
                    if user.email != DEMO_EMAIL or user.is_staff or user.is_superuser:
                        raise CommandError(
                            "The demo username belongs to a different or privileged account. "
                            "Refusing to modify it."
                        )
                    created_user = False
                else:
                    if User.objects.filter(email__iexact=DEMO_EMAIL).exists():
                        raise CommandError("The demo email belongs to another account.")
                    user = User(username=DEMO_USERNAME, email=DEMO_EMAIL, first_name="CoverWorth", last_name="Demo")
                    created_user = True

                # Generate only for a newly created user; never rotate a password
                # on a rerun unless the developer explicitly supplied one.
                generated_password = None
                if created_user or (password and not user.check_password(password)):
                    if not password:
                        generated_password = secrets.token_urlsafe(24)
                        password = generated_password
                    user.set_password(password)
                    user.save()

                if options["reset"]:
                    ids = [demo_id("inventory", spec["slug"]) for spec in DEMO_INVENTORIES]
                    seeded = Inventory.objects.filter(owner=user, public_id__in=ids)
                    # Deletion temporarily clears parent links. Two units can
                    # have rooms with the same name without a root-name conflict.
                    Location.objects.filter(
                        inventory__in=seeded, archived_at__isnull=True
                    ).update(archived_at=now())
                    seeded.delete()

                # Keep the previous seeded inventory available to restore.
                Inventory.objects.filter(
                    owner=user,
                    public_id=demo_id("inventory", "home"),
                    archived_at__isnull=True,
                ).update(archived_at=now())

                for spec in DEMO_INVENTORIES:
                    slug = spec["slug"]
                    inventory = upsert_scoped(
                        Inventory, demo_id("inventory", slug), "owner", user,
                        {
                            "name": spec["name"],
                            "description": spec["description"],
                            "inventory_type": spec["inventory_type"],
                            "default_currency": "USD",
                            "archived_at": None,
                        },
                    )
                    categories = {
                        name: upsert_scoped(
                            Category, demo_id("category", slug, name), "inventory", inventory,
                            {"name": name, "description": "Sample category", "archived_at": None},
                        )
                        for name in spec["categories"]
                    }
                    locations = {}
                    for key, name, parent_key in spec["locations"]:
                        locations[key] = upsert_scoped(
                            Location, demo_id("location", slug, key), "inventory", inventory,
                            {"name": name, "parent": locations.get(parent_key), "archived_at": None},
                        )

                    InventoryValueSnapshot.objects.update_or_create(
                        inventory=inventory,
                        month_end=last_month_end,
                        defaults={
                            field: Decimal(amount)
                            for field, amount in spec["prior_totals"].items()
                        },
                    )

                    for item_data in spec["items"]:
                        archived = item_data.get("archived", False)
                        values = {
                            "name": item_data["name"],
                            "category": categories[item_data["category"]],
                            "location": locations[item_data["location"]],
                            "description": item_data.get("description", ""),
                            "notes": item_data.get("notes", ""),
                            "brand": item_data.get("brand", ""),
                            "model_number": item_data["model_number"],
                            "serial_number": item_data.get("serial_number", ""),
                            "condition": item_data.get("condition", ItemCondition.UNKNOWN),
                            "quantity": item_data.get("quantity", 1),
                            "purchase_date": item_data.get("purchase_date"),
                            "purchase_amount": Decimal(item_data["purchase_amount"]),
                            "manual_value": (
                                Decimal(item_data["manual_value"])
                                if "manual_value" in item_data else None
                            ),
                            "valuation_date": (
                                valuation_timestamp if "manual_value" in item_data else None
                            ),
                            "current_estimated_amount": None,
                            "archived_at": archived_timestamp if archived else None,
                            "is_archived": archived,
                        }
                        item = upsert_scoped(
                            Item, demo_id("item", slug, item_data["key"]),
                            "inventory", inventory, values,
                        )
                        for key in photo_keys(item_data):
                            seed_photo(item, slug, key)
                        if values["manual_value"] is not None:
                            upsert_scoped(
                                ValuationRun,
                                demo_id("valuation", slug, item_data["key"]),
                                "item", item,
                                {
                                    "requested_by": user,
                                    "valuation_type": ValuationType.MANUAL,
                                    "status": ValuationStatus.SUCCESS,
                                    "estimated_amount": values["manual_value"],
                                    "currency": "USD",
                                    "algorithm_version": "demo-seed-v1",
                                    "input_snapshot": {
                                        "demo_fixture": True,
                                        "note": "Sample manual value; not a live eBay estimate.",
                                    },
                                    "started_at": valuation_timestamp,
                                    "completed_at": valuation_timestamp,
                                },
                            )
        except (IntegrityError, ValidationError) as exc:
            raise CommandError(
                "Cannot seed demo records due to an existing data conflict: " + str(exc)
            ) from exc

        counts = {
            "inventories": Inventory.objects.filter(owner=user, public_id__in=[
                demo_id("inventory", spec["slug"]) for spec in DEMO_INVENTORIES
            ]).count(),
            "categories": sum(len(spec["categories"]) for spec in DEMO_INVENTORIES),
            "locations": sum(len(spec["locations"]) for spec in DEMO_INVENTORIES),
            "items": sum(len(spec["items"]) for spec in DEMO_INVENTORIES),
            "archived items": sum(
                item.get("archived", False)
                for spec in DEMO_INVENTORIES
                for item in spec["items"]
            ),
        }
        self.stdout.write(self.style.SUCCESS(
            "Demo data ready for username '" + DEMO_USERNAME + "': "
            + ", ".join(f"{count} {label}" for label, count in counts.items())
            + "."
        ))
        if generated_password:
            self.stdout.write("Generated demo password (shown once): " + generated_password)
        elif password:
            self.stdout.write("Demo login password is the configured COVERWORTH_DEMO_PASSWORD.")
        else:
            self.stdout.write("Existing demo password preserved; set COVERWORTH_DEMO_PASSWORD to change it.")
