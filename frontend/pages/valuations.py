from unittest import result

import requests
from concurrent.futures import ThreadPoolExecutor
from nicegui import app, ui, run
from backend_client import BACKEND_URL, authenticated_session, csrf_headers
from utilities.nav_wrapper import build_app_shell
from utilities.attachments import attachment_url
from utilities.inventory_table import add_view_mode_toggle, render_data_table
from pages.inventory import (
    fetch_inventory_categories,
    fetch_inventory_id,
    fetch_inventory_locations,
)
from utilities.page_states import (
    BACKEND_UNAVAILABLE,
    NOT_ENOUGH_COMPARABLES,
    VALUATION_UNAVAILABLE,
    PageLoadError,
    SessionExpired,
    end_session,
    request_failed,
    show_error_state,
)


# ============================================================
# COVERWORTH - VALUATIONS PAGE
# ------------------------------------------------------------
# Uses mock data for the frontend implementation.
# This comment is for testing the automatic frontend/backend integration testing and will be removed.
#
# TODO:
#   - valuation rows can come from the Django API
#   - "Update" can trigger a valuation endpoint
#   - AI Valuation Preview can display real market data
# ============================================================


# CSS
# ============================================================
ui.add_css("""
    body {
        background: #f4f7fb;
        color: #0f172a;
        font-family: Inter, Roboto, Arial, sans-serif;
    }

    .nicegui-content {
        padding: 0 !important;
    }


    /* ========================================================
       PAGE
       ======================================================== */

    .valuations-card {
        background: white;

        border: 1px solid #e1e7ef;
        border-radius: 12px;

        box-shadow:
            0 2px 8px rgba(15, 23, 42, 0.04);
    }

    .muted {
        color: #64748b;
    }


    /* ========================================================
       VALUATION TABS
       ======================================================== */

    .valuation-tabs {
        border-bottom: 1px solid #e2e8f0;
    }

    .valuation-tabs .q-tab {
        text-transform: none;
        font-weight: 500;
        min-height: 50px;
    }

    .valuation-tabs .q-tab--active {
        font-weight: 600;
    }


    /* ========================================================
       FILTERS
       ======================================================== */

    .filter-control .q-field__control {
        min-height: 44px;
    }


    /* ========================================================
       ITEM IMAGE PLACEHOLDER
       ======================================================== */

    .valuation-item-icon {
        width: 48px;
        height: 48px;
        overflow: hidden;

        background: #f1f5f9;

        border-radius: 8px;

        display: flex;
        align-items: center;
        justify-content: center;

        flex-shrink: 0;
    }

    .data-table.valuation-table.grid-view {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
        gap: 16px;
        min-width: 0;
    }

    .data-table.valuation-table.grid-view .data-table-header {
        display: none !important;
    }

    .data-table.valuation-table.grid-view .data-table-row {
        grid-template-columns: 32px minmax(0, 1fr) minmax(0, 1fr) !important;
        grid-template-areas:
            "check item item"
            "value value updated"
            "status actions actions";
        gap: 12px;
        align-items: center;
    }

    .data-table.valuation-table.grid-view .valuation-item-cell {
        grid-area: item;
    }

    .data-table.valuation-table.grid-view .valuation-current-value-cell {
        grid-area: value;
        font-size: 18px;
        font-weight: 700;
    }

    .data-table.valuation-table.grid-view .valuation-updated-cell {
        grid-area: updated;
    }

    .data-table.valuation-table.grid-view .data-table-row > :nth-child(1) {
        grid-area: check;
    }

    .data-table.valuation-table.grid-view .data-table-row > :nth-child(5) {
        grid-area: status;
    }

    .data-table.valuation-table.grid-view .data-table-row > :nth-child(6) {
        grid-area: actions;
        justify-self: end;
    }


    /* ========================================================
       STATUS BADGES
       ======================================================== */

    .valuation-current {
        display: inline-block;

        width: fit-content;

        padding: 5px 12px;

        border-radius: 999px;

        background: #dcfce7;
        color: #166534;

        font-size: 12px;
        font-weight: 600;
    }

    .valuation-review {
        display: inline-block;

        width: fit-content;

        padding: 5px 12px;

        border-radius: 999px;

        background: #fee2e2;
        color: #b91c1c;

        font-size: 12px;
        font-weight: 600;
    }


    /* ========================================================
       TABLE FOOTER
       ======================================================== */

    .table-footer {
        width: 100%;

        padding: 14px 12px 4px 12px;
    }


    /* ========================================================
       AI PREVIEW
       ======================================================== */

    .ai-preview-card {
        background: white;

        border: 1px solid #e1e7ef;
        border-radius: 12px;

        box-shadow:
            0 2px 8px rgba(15, 23, 42, 0.04);
    }

    .preview-section {
        min-width: 0;
    }

    .preview-divider {
        width: 1px;
        align-self: stretch;
        background: #e2e8f0;
    }

    .preview-image {
        width: 125px;
        height: 125px;
        overflow: hidden;

        border-radius: 10px;

        background: #eef2f7;

        display: flex;
        align-items: center;
        justify-content: center;

        flex-shrink: 0;
    }

    .confidence-bar {
        height: 9px;

        border-radius: 999px;

        background: #e2e8f0;

        overflow: hidden;
    }

    .confidence-fill {
        height: 100%;

        border-radius: 999px;
    }

    .ai-callout {
        background: #eff6ff;
        color: #1d4ed8;

        border-radius: 8px;

        padding: 12px 14px;
    }


    /* ========================================================
       RESPONSIVE
       ======================================================== */

    @media (max-width: 1050px) {

        .preview-content {
            flex-direction: column !important;
        }

        .preview-divider {
            width: 100%;
            height: 1px;
        }
    }
""", shared=True)

def fetch_inventory_items(cookies):
    """Load inventory items from Django, raising instead of returning []."""

    if not cookies:
        raise SessionExpired()

    try:
        response = authenticated_session(cookies).get(
            f"{BACKEND_URL}/api/items/",
            timeout=10,
        )
        if response.status_code == 401:
            raise SessionExpired()
        response.raise_for_status()
        return response.json().get("items", [])
    except (requests.RequestException, ValueError) as error:
        raise PageLoadError(request_failed("your inventory", error)) from error

def fetch_primary_photo(item_id, cookies):
    """Return the raw file_url of an item's first photo attachment, or ''."""
    try:
        response = authenticated_session(cookies).get(
            f"{BACKEND_URL}/api/item/{item_id}/attachments/",
            timeout=5,
        )
        if response.ok:
            for attachment in response.json().get("attachments", []):
                if attachment.get("file_type") == "photo" and attachment.get("file_url"):
                    return attachment["file_url"]
    except (requests.RequestException, ValueError):
        pass
    return ""


def add_missing_photos(items, cookies):
    """Fill in primary_photo_url for items the list endpoint didn't give one for."""
    missing = [i for i in items if not i.get("primary_photo_url") and i.get("public_id")]
    if not missing:
        return

    with ThreadPoolExecutor(max_workers=8) as pool:
        urls = list(pool.map(lambda i: fetch_primary_photo(i["public_id"], cookies), missing))

    for item, url in zip(missing, urls):
        item["primary_photo_url"] = url


def raise_for_backend_error(response):
    """Raise with a message that is safe to show, preferring the backend's own."""

    if response.status_code == 401:
        raise SessionExpired()

    if response.ok:
        return

    # Django answers 502 when eBay itself failed; say so in plain words.
    if response.status_code == 502:
        raise requests.HTTPError(VALUATION_UNAVAILABLE, response=response)

    try:
        message = response.json().get("error")
    except ValueError:
        message = None

    raise requests.HTTPError(
        message or "Something went wrong. Please try again.",
        response=response,
    )

def fetch_ebay_categories(query, cookies, mode="suggest"):
    if not cookies:
        raise SessionExpired()

    response = authenticated_session(cookies).get(
        f"{BACKEND_URL}/api/valuation/category-suggestions/",
        params={"q": query, "mode": mode},
        timeout=60,
    )
    raise_for_backend_error(response)
    return response.json()["categories"]

def fetch_live_valuation(item_id, cookies, category_id=None, category_label=None):
    """Request a live valuation from Django."""

    if not cookies:
        raise SessionExpired()

    session = authenticated_session(cookies)

    response = session.post(
        f"{BACKEND_URL}/api/item/{item_id}/valuation/",
        headers=csrf_headers(session),
        timeout=45,
        params={
            "ebay_category_id": category_id,
            "ebay_category_label": category_label,
        } if category_id else None,
    )

    raise_for_backend_error(response)

    return response.json()

def fetch_valuation_history(item_id, cookies):
    """Retrieve previous valuations for an inventory item."""

    if not cookies:
        raise SessionExpired()

    session = authenticated_session(cookies)

    response = session.get(
        f"{BACKEND_URL}/api/item/{item_id}/valuation/history/",
        timeout=15,
    )

    raise_for_backend_error(response)

    return response.json()

def exclude_live_comparable(item_id, run_id, listing_id, cookies):
    if not cookies:
        raise SessionExpired()

    session = authenticated_session(cookies)
    response = session.post(
        f"{BACKEND_URL}/api/item/{item_id}/valuation/exclude/",
        headers=csrf_headers(session),
        data={"valuation_run_id": run_id, "listing_id": listing_id},
        timeout=15,
    )
    raise_for_backend_error(response)
    return response.json()

def accept_live_valuation(item_id, valuation_run_id, cookies):
    if not cookies:
        raise SessionExpired()

    session = authenticated_session(cookies)

    response = session.post(
        f"{BACKEND_URL}/api/item/{item_id}/valuation/accept/",
        json={"valuation_run_id": valuation_run_id},
        headers=csrf_headers(session),
        timeout=30,
    )

    raise_for_backend_error(response)
    return response.json()

def undo_live_valuation(item_id, valuation_run_id, cookies):
    if not cookies:
        raise SessionExpired()

    session = authenticated_session(cookies)
    response = session.post(
        f"{BACKEND_URL}/api/item/{item_id}/valuation/undo/",
        headers=csrf_headers(session),
        data={"valuation_run_id": valuation_run_id},
        timeout=15,
    )
    raise_for_backend_error(response)

# ============================================================
# VALUATIONS PAGE
# ============================================================

@ui.page("/valuations")
async def valuations_page():

    if not app.storage.user.get("auth_cookies"):
        ui.navigate.to("/")
        return

    ui.page_title(
        "Valuations | CoverWorth"
    )


    build_app_shell(
        "Valuations",
        username=app.storage.user.get("username", "User"),
    )

    with ui.column().classes(
        "valuations-container page-content-frame "
        "items-center justify-center gap-3 p-8"
    ) as loading:
        ui.spinner(size="lg")
        ui.label("Loading valuations...").classes("muted")

    await ui.context.client.connected()
    cookies = app.storage.user.get("auth_cookies")

    try:
        inventory_items = await run.io_bound(
            fetch_inventory_items,
            cookies,
        )
        inventory_id = await run.io_bound(fetch_inventory_id, cookies)
        locations = (
            await run.io_bound(fetch_inventory_locations, inventory_id, cookies)
            if inventory_id
            else []
        )
        categories = (
            await run.io_bound(fetch_inventory_categories, inventory_id, cookies)
            if inventory_id
            else []
        )
    except SessionExpired:
        end_session()
        return
    except PageLoadError as error:
        loading.delete()
        with ui.column().classes("valuations-container page-content-frame p-7"):
            show_error_state(str(error), title="Valuations unavailable")
        return

    try:
        await run.io_bound(add_missing_photos, inventory_items, cookies)
    except Exception:
        pass  # Photos are optional; rows fall back to an icon.

    location_options = {"all": "All Locations"}
    location_options.update({
                location["public_id"]: location["path"]
                for location in (locations or [])
            })
    category_options = {"all": "All Categories"}
    category_options.update({
        category["public_id"]: category["name"]
        for category in categories
    })
    loading.delete()

    live_valuation = {"result": None, "photo_url": None}

    def action_failed(error: Exception) -> str:
        """Plain wording for a failed valuation action, never a raw exception."""
        if isinstance(error, (requests.ConnectionError, requests.Timeout)):
            return BACKEND_UNAVAILABLE
        if isinstance(error, requests.HTTPError):
            return str(error)
        return "Something went wrong. Please try again."

    def open_refine_search(item):
        with ui.dialog() as dialog, ui.card().classes("w-[540px] max-w-full p-5 gap-3"):
            ui.label("Smart Search").classes("text-lg font-semibold")
            ui.label(item["name"])
            async def find_categories(mode="suggest"):
                field = category_query if mode == "browse" else product_type
                query = (field.value or "").strip()

                if mode == "browse" and len(query) < 2:
                    ui.notify("Enter at least two characters.", type="warning")
                    return
                if not query:
                    ui.notify("Enter an item to look up.", type="warning")
                    return
                
                common_category.set_value(None)
                common_category.set_value(None)
                category.set_options({}, value=None)
                find_button.disable()
                browse_button.disable()
                try:
                    cookies = app.storage.user.get("auth_cookies")
                    choices = await run.io_bound(
                        fetch_ebay_categories, query, cookies, mode
                    )
                    category.set_options(choices, value=None)
                    if not choices:
                        ui.notify("No categories found. Try a different search.")
                except Exception as error:
                    ui.notify(action_failed(error), type="negative")
                finally:
                    find_button.enable()
                    browse_button.enable()

            async def search_again():
                if not category.value:
                    ui.notify("Choose a search category.", type="warning")
                    return
                dialog.close()
                await update_valuation(
                    item,
                    category_id=category.value,
                    category_label=category.options[category.value],
                )

            async def browse_categories():
                await find_categories(mode="browse")

            def choose_common_category(event):
                if event.value:
                    category.set_options(
                        {event.value: common_category.options[event.value]},
                        value=event.value,
                    )

            common_category = ui.select(
                {},
                label="Common eBay categories",
                on_change=choose_common_category,
            ).classes("w-full")

            category_query = ui.input(
                label="Search by eBay category name",
                placeholder="e.g. Cars & Trucks",
            ).classes("w-full")
            browse_button = ui.button("Browse categories", on_click=browse_categories)

            product_type = ui.input(
                label="Get suggestions for an item",
                value=item["name"],
            ).classes("w-full")
            find_button = ui.button("Suggest categories", on_click=find_categories)

            category = ui.select({}, label="Choose an eBay category").classes("w-full")

            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Search again", on_click=search_again)

            async def load_common_categories():
                try:
                    cookies = app.storage.user.get("auth_cookies")
                    choices = await run.io_bound(
                        fetch_ebay_categories, "", cookies, "common"
                    )
                    common_category.set_options(choices)
                except Exception as error:
                    ui.notify(action_failed(error), type="negative")

            ui.timer(0.1, load_common_categories, once=True)

        dialog.open()

    async def update_valuation(item, *, category_id=None, category_label=None):
        item_id = item.get("public_id")

        if not item_id:
            ui.notify(
                "This item is mock data and has no Django item ID.",
                type="warning",
            )
            return

        ui.notify(f'Fetching live valuation for {item["name"]}...')

        try:
            cookies = app.storage.user.get("auth_cookies")

            result = await run.io_bound(
                fetch_live_valuation,
                item_id,
                cookies,
                category_id,
                category_label,
            )

        except SessionExpired:
            end_session()
            return

        except requests.RequestException as error:
            ui.notify(action_failed(error), type="negative")
            return

        if result.get("estimate") is not None:
            ui.notify(
                f'Live estimate: ${result["estimate"]:,.2f}',
                type="positive",
            )
        else:
            ui.notify(result.get("message") or NOT_ENOUGH_COMPARABLES, type="warning")

        live_valuation["result"] = result
        live_valuation["comparables_open"] = False
        live_valuation["photo_url"] = item.get("primary_photo_url") or None
        # A fetched estimate is a preview. Saved values change only after Accept.
        valuation_preview.refresh()

    def cancel_valuation():
        live_valuation["result"] = None
        live_valuation["photo_url"] = None
        valuation_preview.refresh()
        ui.notify("Valuation preview cancelled.")

    async def show_valuation_history(item):
        item_id = item.get("public_id")

        if not item_id:
            ui.notify("This item has no Django item ID.", type="warning")
            return

        try:
            cookies = app.storage.user.get("auth_cookies")

            result = await run.io_bound(
                fetch_valuation_history,
                item_id,
                cookies,
            )

        except SessionExpired:
            end_session()
            return

        except (requests.RequestException, ValueError) as error:
            ui.notify(
                request_failed("this item's valuation history", error),
                type="negative",
            )
            return

        history = result.get("history", [])

        with ui.dialog() as dialog, ui.card().classes("w-[750px] max-w-full p-5 gap-4"):

            with ui.row().classes("w-full items-center justify-between"):
                ui.label(
                    f'Valuation History — {item["name"]}'
                ).classes("text-xl font-bold")

                ui.button(
                    icon="close",
                    on_click=dialog.close,
                ).props("flat round")

            if not history:
                ui.label("No previous valuations found.")

            for valuation in history:
                estimate = valuation.get("estimate")
                date = valuation.get("requested_at", "")
                comparables = valuation.get("comparables", [])

                with ui.expansion(
                    f'${estimate:,.2f}' if estimate is not None else "No estimate",
                    icon="history",
                ).classes("w-full border rounded-lg"):

                    ui.label(f"Date: {date[:10]}")
                    range_low = valuation.get("range_low")
                    range_high = valuation.get("range_high")
                    if range_low is not None and range_high is not None:
                        ui.label(f"Estimated range: ${range_low:,.2f} – ${range_high:,.2f}")
                    ui.label(
                        f'Comparable listings used: {valuation["sample_count"]}'
                    )

                    ui.separator()

                    if not comparables:
                        ui.label(
                            "No comparable listing evidence saved for this valuation."
                        ).classes("text-sm text-gray-500")

                    for listing in comparables:
                        with ui.row().classes(
                            "w-full items-center justify-between gap-3"
                        ):
                            with ui.column().classes("gap-1 flex-1"):
                                ui.label(
                                    listing["title"]
                                ).classes("text-sm")

                                if listing.get("url"):
                                    ui.link(
                                        "View on eBay",
                                        listing["url"],
                                        new_tab=True,
                                    ).classes("text-xs")

                            ui.label(
                                f'${listing["price"]:,.2f}'
                            ).classes("font-semibold")

            ui.button(
                "Close",
                on_click=dialog.close,
            ).props("outline color=primary")

        dialog.open()

    async def undo_valuation(item):
        try:
            await run.io_bound(
                undo_live_valuation,
                item["public_id"],
                item["undo_valuation_run_id"],
                app.storage.user.get("auth_cookies"),
            )
        except Exception as error:
            ui.notify(action_failed(error), type="negative")
            return

        ui.navigate.reload()

    async def exclude_comparable(preview, listing_id):
        if live_valuation.get("busy") or live_valuation["result"] is not preview:
            return

        live_valuation["busy"] = True
        try:
            revised = await run.io_bound(
                exclude_live_comparable,
                preview["item_id"],
                preview["valuation_run_id"],
                listing_id,
                app.storage.user.get("auth_cookies"),
            )
        except SessionExpired:
            end_session()
        except requests.RequestException as error:
            ui.notify(f"Could not exclude the listing. {action_failed(error)}", type="negative")
        else:
            if live_valuation["result"] is preview:
                live_valuation["result"] = revised
                live_valuation["comparables_open"] = True
                valuation_preview.refresh()
        finally:
            live_valuation["busy"] = False

    async def accept_valuation():
        if live_valuation.get("busy"):
            return

        result = live_valuation["result"]

        if not result or not result.get("valuation_run_id"):
            ui.notify(
                "Please update an item's valuation first.",
                type="warning",
            )
            return

        item_id = result["item_id"]
        valuation_run_id = result["valuation_run_id"]
        live_valuation["busy"] = True

        try:
            cookies = app.storage.user.get("auth_cookies")

            saved = await run.io_bound(
                accept_live_valuation,
                item_id,
                valuation_run_id,
                cookies,
            )

        except SessionExpired:
            end_session()
            return

        except requests.RequestException as error:
            ui.notify(
                f"Could not save the valuation. {action_failed(error)}",
                type="negative",
            )
            return

        finally:
            live_valuation["busy"] = False

        if saved.get("success"):
            for item in inventory_items:
                if item["public_id"] == item_id:
                    item["estimated_value"] = saved["estimated_value"]
                    item["current_value"] = saved["estimated_value"]
                    item["effective_value"] = saved["effective_value"]
                    item["effective_value_source"] = saved["effective_value_source"]
                    item["accepted_ebay_category"] = saved.get("accepted_ebay_category")
                    item["undo_valuation_run_id"] = saved.get("undo_valuation_run_id")
                    item["status"] = "Current"
                    item["days_old"] = 0
                    item["last_updated"] = "Just now"
                    break

            valuation_table.refresh()

            ui.notify(
                f'Valuation saved: ${saved["estimated_value"]:,.2f}',
                type="positive",
            )


    from datetime import datetime, timezone

    today = datetime.now(timezone.utc)

    for item in inventory_items:
        item["icon"] = "inventory_2"
        item["primary_photo_url"] = attachment_url(item.get("primary_photo_url") or "")
        item["category"] = item.get("category") or "Uncategorized"
        item["location"] = item.get("location") or "Unspecified"

        item["current_value"] = float(item.get("estimated_value") or 0)

        updated_at = item.get("valuation_date")
        if updated_at:
            updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            item["days_old"] = (today - updated).days
            item["last_updated"] = f'{item["days_old"]} days ago'
        else:
            item["days_old"] = 999
            item["last_updated"] = "Never"

        item["status"] = (
            "Current" if item.get("effective_value_source") in ("manual", "estimated")
            else "Needs Review"
        )

    # ========================================================
    # PAGE CONTENT
    # ========================================================

    with ui.column().classes(
        "valuations-container page-content-frame p-7 gap-5"
    ): 

        # ----------------------------------------------------
        # PAGE HEADER
        # ----------------------------------------------------

        with ui.row().classes(
            "w-full items-center justify-between"
        ):

            with ui.column().classes(
                "gap-0"
            ):

                ui.label(
                    "Valuations"
                ).classes(
                    "text-4xl "
                    "font-bold "
                    "tracking-tight"
                )

                ui.label(
                    "Keep your inventory values up to date. Getting unrelated results? " \
                    "Use Smart Search to choose an eBay category and try again. You " \
                    "can review the listings before accepting an estimate."
                ).classes(
                    "text-base muted"
                )


        # ====================================================
        # VALUATION TABLE CARD
        # ====================================================

        with ui.card().classes(
            "valuations-card w-full p-0 gap-0"
        ):


            # ------------------------------------------------
            # TABS
            # ------------------------------------------------

            with ui.tabs().classes(
                "valuation-tabs w-full px-4"
            ) as tabs:
                all_tab = ui.tab("all", label="All Items")
                review_tab = ui.tab("review", label="Needs Review")
                recent_tab = ui.tab("recent", label="Updated Recently")


            # ------------------------------------------------
            # FILTERS
            # ------------------------------------------------

            with ui.row().classes(
                "w-full "
                "items-center "
                "gap-3 "
                "flex-wrap "
                "p-4"
            ):


                def refresh_table():
                    valuation_table.refresh()

                search_input = ui.input(
                    placeholder="Search your inventory...",
                    on_change=lambda _:
                    refresh_table(),
                ).props(
                    "outlined dense "
                    "prepend-icon=search "
                    "clearable"
                ).classes(
                    "filter-control "
                    "min-w-[300px] "
                    "flex-1"
                )


                category_filter = ui.select(
                    category_options,
                    value="all",
                    on_change=lambda _: refresh_table(),
                ).props("outlined dense").classes("filter-control w-[190px]")

                location_filter = ui.select(
                    location_options,
                    value="all",
                    on_change=lambda _: refresh_table(),
                ).props("outlined dense").classes("filter-control w-[190px]")


                view_mode = add_view_mode_toggle(
                    lambda: valuation_table.refresh()
                )


            # =================================================
            # REFRESHABLE TABLE
            # =================================================

            @ui.refreshable
            def valuation_table():

                search_text = (
                    search_input.value or ""
                ).strip().lower()

                category = category_filter.value
                location = location_filter.value

                selected_tab = tabs.value

                filtered_items = []

                total_count = len(inventory_items)

                review_count = sum(
                    item["status"] == "Needs Review" for item in inventory_items
                )
                recent_count = sum(
                    item["days_old"] <= 30 for item in inventory_items
                )

                all_tab.set_label(f"All Items ({total_count})")
                review_tab.set_label(f"Needs Review ({review_count})")
                recent_tab.set_label(f"Updated Recently ({recent_count})")
                                
                for item in inventory_items:

                    # -----------------------------------------
                    # SEARCH FILTER
                    # -----------------------------------------

                    if search_text:

                        searchable = (
                            f'{item["name"]} '
                            f'{item["category"]} '
                            f'{item["location"]}'
                        ).lower()

                        if search_text not in searchable:
                            continue


                    # -----------------------------------------
                    # CATEGORY FILTER
                    # -----------------------------------------   
                                     
                    if category != "all" and item.get("category_id") != category:
                        continue

                    # -----------------------------------------
                    # LOCATION FILTER
                    # -----------------------------------------

                    if location != "all" and item.get("location_id") != location:
                        continue


                    # -----------------------------------------
                    # TAB FILTER
                    # -----------------------------------------

                    if selected_tab == "review" and item["status"] != "Needs Review":
                        continue

                    if selected_tab == "recent" and item["days_old"] > 30:
                        continue


                    filtered_items.append(
                        item
                    )


                def render_valuation_header():
                    for label in ("Item", "Current Value", "Last Updated", "Status"):
                        with ui.row().classes("items-center gap-1"):
                            ui.label(label)
                            ui.icon("unfold_more").classes("text-sm")
                    ui.label("Actions")

                def render_valuation_row(item):
                    with ui.row().classes(
                        "valuation-item-cell items-center gap-3 flex-nowrap"
                    ):
                        with ui.element("div").classes("valuation-item-icon"):
                            if item.get("primary_photo_url"):
                                ui.image(item["primary_photo_url"]).classes(
                                    "w-full h-full object-cover"
                                )
                            else:
                                ui.icon(item["icon"]).classes(
                                    "text-2xl text-slate-600"
                                )

                        with ui.column().classes("gap-0 min-w-0"):
                            ui.label(item["name"]).classes(
                                "text-sm font-semibold"
                            )
                            ui.label(item["category"]).classes("text-xs muted")
                            if item.get("accepted_ebay_category"):
                                ui.label(
                                    f'eBay category: {item["accepted_ebay_category"]}'
                                ).classes("text-xs muted break-words")

                    ui.label(
                        f'${item["current_value"]:,.2f}'
                        if item.get("estimated_value") is not None
                        else "Not valued"
                    ).classes(
                        "valuation-current-value-cell text-sm font-semibold"
                    ).mark(f'valuation-value-{item["public_id"]}')
                    ui.label(item["last_updated"]).classes(
                        "valuation-updated-cell text-sm text-slate-600"
                    )

                    if item["status"] == "Current":
                        ui.label("Current").classes("valuation-current")
                    else:
                        ui.label("Needs Review").classes("valuation-review")

                    with ui.row().classes("items-center gap-2 flex-nowrap"):
                        with ui.column().classes("items-stretch gap-1"):
                            ui.button(
                                "Update",
                                on_click=lambda item=item: update_valuation(item),
                            ).props("unelevated color=primary dense no-caps")

                            ui.button(
                                "Smart Search",
                                on_click=lambda item=item: open_refine_search(item),
                            ).props("unelevated color=amber-4 text-color=grey-10 dense no-caps").classes("whitespace-nowrap")

                        with ui.button(icon="more_vert").props(
                            "flat round dense color=grey-8"
                        ):
                            with ui.menu():
                                if item.get("undo_valuation_run_id"):
                                    ui.menu_item(
                                        "Undo accepted valuation",
                                        on_click=lambda item=item: undo_valuation(item),
                                    )
                                ui.menu_item(
                                    "View Item",
                                    on_click=lambda item=item: ui.navigate.to(
                                        f'/item/{item["public_id"]}'
                                    ),
                                )
                                ui.menu_item("Valuation History", on_click=lambda item=item: show_valuation_history(item))
                                ui.menu_item("Update Valuation")

                def render_valuation_footer():
                    with ui.row().classes(
                        "table-footer items-center justify-between"
                    ):
                        ui.label(
                           f"Showing {len(filtered_items)} of {total_count} items"
                        ).classes("text-sm muted")

                        with ui.row().classes("items-center gap-4"):
                            ui.label("Rows per page:").classes("text-sm muted")
                            ui.select([6, 12, 24], value=6).props(
                                "dense borderless"
                            ).classes("w-16")
                            ui.label(
                                f"1–{len(filtered_items)} of {total_count}"
                                if filtered_items
                                else f"0 of {total_count}"
                            ).classes("text-sm")
                            ui.button(icon="chevron_left").props(
                                "flat round disable color=grey-6"
                            )
                            ui.button(icon="chevron_right").props(
                                "flat round color=primary"
                            )

                render_data_table(
                    filtered_items,
                    view_mode=view_mode,
                    grid_columns=(
                        "50px minmax(260px, 2fr) minmax(145px, 1fr) "
                        "minmax(150px, 1fr) minmax(145px, 1fr) 160px"
                    ),
                    wrapper_class="valuation-table-wrapper",
                    table_class="valuation-table",
                    header_class="valuation-grid valuation-header",
                    row_class="valuation-grid valuation-row",
                    render_header=render_valuation_header,
                    render_row=render_valuation_row,
                    empty_padding="py-14",
                    **(
                        {
                            "empty_icon": "search_off",
                            "empty_title": "No items match these filters",
                            "empty_description": "Try a different search, category, location, or tab.",
                        }
                        if inventory_items
                        else {
                            "empty_icon": "price_check",
                            "empty_title": "No items to value yet",
                            "empty_description": "Add items to your inventory, then come back to estimate their value.",
                            "empty_action_label": "Go to Inventory",
                            "empty_action_icon": "inventory_2",
                            "on_empty_action": lambda: ui.navigate.to("/inventory"),
                        }
                    ),
                    render_footer=render_valuation_footer,
                )

            valuation_table()


            # Refresh when user changes tabs
            tabs.on_value_change(
                lambda _:
                valuation_table.refresh()
            )


        # ====================================================
        # AI VALUATION PREVIEW
        # ====================================================

        @ui.refreshable
        def valuation_preview():
            result = live_valuation["result"]

            preview = {
                "name": result["item_name"] if result else "Select an item to value",
                "estimate": result.get("estimate") if result else None,
                "range_low": result.get("range_low") if result else None,
                "range_high": result.get("range_high") if result else None,
                "confidence": result.get("confidence", "insufficient") if result else "N/A",
                "sample_count": result.get("sample_count", 0) if result else 0,
            }

            with ui.card().classes(
                "ai-preview-card "
                "w-full p-5 gap-4"
            ):


                # ------------------------------------------------
                # PREVIEW HEADER
                # ------------------------------------------------

                with ui.column().classes(
                    "gap-0"
                ):

                    ui.label(
                        "AI Valuation Preview"
                    ).classes(
                        "text-2xl font-bold"
                    )

                    ui.label(
                        "Review AI-powered estimates before "
                        "updating your item values."
                    ).classes(
                        "text-sm muted"
                    )


                # ------------------------------------------------
                # PREVIEW CONTENT
                # ------------------------------------------------

                with ui.row().classes(
                    "preview-content "
                    "w-full "
                    "items-stretch "
                    "gap-6 "
                    "flex-nowrap"
                ):


                    # =============================================
                    # ITEM / ESTIMATE
                    # =============================================

                    with ui.row().classes(
                        "preview-section "
                        "items-center "
                        "gap-5 "
                        "flex-1"
                    ):


                        with ui.element(
                            "div"
                        ).classes(
                            "preview-image"
                        ):

                            if live_valuation.get("photo_url"):
                                ui.image(
                                    live_valuation["photo_url"]
                                ).classes(
                                    "w-full h-full object-cover"
                                )
                            else:
                                ui.icon(
                                    "photo_camera"
                                ).classes(
                                    "text-6xl "
                                    "text-slate-600"
                                )


                        with ui.column().classes(
                            "gap-1"
                        ):

                            ui.label(
                                preview["name"]
                            ).classes(
                                "text-lg font-bold"
                            )

                            ui.label(
                                "Current estimate"
                            ).classes(
                                "text-sm muted"
                            )

                            ui.label(
                                f'${preview["estimate"]:,.2f}'
                                if preview["estimate"] is not None
                                else "Not yet valued"
                            ).classes(
                                "text-3xl font-bold"
                            )

                            ui.label(
                                "Estimated market range"
                            ).classes(
                                "text-sm muted mt-2"
                            )

                            ui.label(
                                f'${preview["range_low"]:,.2f} – ${preview["range_high"]:,.2f}'
                                if preview["range_low"] is not None
                                and preview["range_high"] is not None
                                else "No range available"
                            ).classes(
                                "text-lg "
                                "font-bold "
                                "text-blue-900"
                            )


                    # Divider
                    ui.element(
                        "div"
                    ).classes(
                        "preview-divider"
                    )


                    # =============================================
                    # MARKET SOURCES
                    # =============================================

                    with ui.column().classes(
                        "preview-section "
                        "gap-2 "
                        "flex-1"
                    ):

                        ui.label(
                            "Market sources"
                        ).classes(
                            "text-sm muted mb-1"
                        )


                        
                        with ui.row().classes(
                            "w-full "
                            "items-center "
                            "justify-between"
                        ):
                            ui.label(
                                "eBay"
                            ).classes(
                                "text-sm text-slate-700"
                            )

                            ui.label(
                                f'{preview["sample_count"]} comparable '
                                f'{"listing" if preview["sample_count"] == 1 else "listings"}'
                            ).classes(
                                "text-sm font-semibold"
                            )
                            
                        if result and result.get("comparables"):
                            with ui.expansion(
                                "View comparable listings",
                                value=live_valuation.get("comparables_open", False),
                            ).classes("w-full").mark("valuation-preview-comparables"):
                                for listing in result["comparables"]:
                                    with ui.row().classes("w-full justify-between items-start"):
                                        ui.label(listing["title"]).classes("flex-1")
                                        ui.label(f'${listing["price"]:,.2f}')
                                        if result.get("valuation_run_id") and listing.get("listing_id"):
                                            ui.button(
                                                "Exclude",
                                                on_click=lambda preview=result, listing_id=listing["listing_id"]: exclude_comparable(preview, listing_id),
                                            ).props("flat dense no-caps") 
                                    if listing.get("url"):
                                        ui.link("View on eBay", listing["url"], new_tab=True)               


                    # Divider
                    ui.element(
                        "div"
                    ).classes(
                        "preview-divider"
                    )


                    # =============================================
                    # CONFIDENCE / ACCEPT
                    # =============================================

                    with ui.column().classes(
                        "preview-section "
                        "gap-3 "
                        "flex-[1.1]"
                    ):

                        ui.label(
                            "Confidence"
                        ).classes(
                            "text-sm muted"
                        )

                        confidence = preview["confidence"]
                        width, color = {
                            "low": (25, "#b91c1c"),     # red
                            "medium": (50, "#a16207"),  # yellow
                            "high": (100, "#15803d"),    # green
                        }.get(confidence.lower(), (0, "#64748b"))

                        with ui.row().classes("w-full items-center gap-3"):
                            with ui.element("div").classes("confidence-bar flex-1"):
                                if width:
                                    ui.element("div").classes("confidence-fill").style(
                                        f"width: {width}%; background: {color};"
                                    )

                            ui.label(confidence.capitalize() if width else confidence).classes(
                                "text-sm font-semibold"
                            ).style(f"color: {color};")

                        # AI explanation
                        with ui.row().classes(
                            "ai-callout "
                            "w-full "
                            "items-center "
                            "gap-3"
                        ):

                            ui.icon(
                                "auto_awesome"
                            ).classes(
                                "text-2xl"
                            )

                            if not result:
                                callout = "Choose Update on an item to fetch an estimate from eBay."
                            elif preview["estimate"] is None:
                                callout = result.get("message") or NOT_ENOUGH_COMPARABLES
                            else:
                                callout = result.get("message") or (
                                    f'Estimate based on {preview["sample_count"]} '
                                    "comparable eBay listings."
                                )
                            ui.label(callout).classes(
                                "text-sm"
                            ).mark("valuation-preview-callout")

                        ui.label(
                            "Accepting uses this estimate as the item's current value "
                            "and replaces any manual override."
                        ).classes("text-sm muted")

                        # Buttons
                        with ui.row().classes(
                            "w-full "
                            "justify-end "
                            "gap-3 "
                            "mt-auto"
                        ):

                            ui.button(
                                "Cancel",
                                on_click=cancel_valuation,
                            ).props(
                                "outline "
                                "color=grey-7 "
                                "no-caps"
                            ).classes(
                                "px-5"
                            ).mark(
                                "valuation-preview-cancel"
                            )

                            
                            ui.button(
                                f'Accept ${preview["estimate"]:,.2f}'
                                if preview["estimate"] is not None
                                else "No valuation available",

                                on_click=accept_valuation,
                            ).props(
                                "unelevated "
                                "color=primary "
                                "no-caps"
                            ).classes(
                                "px-5"
                            )

        valuation_preview()