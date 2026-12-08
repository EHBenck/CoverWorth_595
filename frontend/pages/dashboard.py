import os
import requests
from nicegui import app, run, ui
from utilities.attachments import attachment_url
from backend_client import BACKEND_URL, authenticated_session, csrf_headers
from utilities.nav_wrapper import build_app_shell
from utilities.page_states import (
    PageLoadError,
    SessionExpired,
    end_session,
    request_failed,
    show_empty_state,
    show_error_state,
)


# COVERWORTH DASHBOARD
BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
# ------------------------------------------------------------------
# DATA FETCHING FROM BACKEND
# ------------------------------------------------------------------

def load_dashboard_data(cookies):
    """Fetch dashboard summary using this browser's Django session.

    A failed request raises instead of returning zeros, so an unreachable
    server is never shown as an empty inventory.
    """
    try:
        response = authenticated_session(cookies).get(
            f"{BACKEND_URL}/api/dashboard/",
            timeout=5,
        )
        if response.status_code == 401:
            raise SessionExpired()
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as error:
        raise PageLoadError(request_failed("your dashboard", error)) from error
    return {
        "summary": data.get("summary", {}),
        "category_data": data.get("category_data", []),
        "recent_items": data.get("recent_items", []),
        "inventory_id": data.get("inventory_id"),
    }


def show_login_page(error_message=""):
    with ui.column().classes("w-full min-h-screen items-center justify-center p-6"):
        with ui.card().classes("w-full max-w-md p-8 gap-5"):
            ui.label("CoverWorth").classes("text-3xl font-bold text-primary")
            ui.label("Sign in to your account").classes("text-lg")

            username = ui.input("Username").props("outlined autocomplete=username").classes("w-full")
            password = ui.input("Password", password=True).props(
                "outlined autocomplete=current-password"
            ).classes("w-full")
            error = ui.label(error_message).classes("text-negative")

            async def submit_login():
                session = requests.Session()
                try:
                    response = session.post(
                        f"{BACKEND_URL}/api/auth/login/",
                        json={"username": username.value, "password": password.value},
                        headers=csrf_headers(session),
                        timeout=5,
                    )
                    if response.status_code == 401:
                        error.text = "Invalid username or password."
                        return
                    response.raise_for_status()
                except requests.RequestException:
                    error.text = "Could not connect to the server. Try again."
                    return
                
                app.storage.user["auth_cookies"] = session.cookies.get_dict()
                app.storage.user["username"] = response.json()["username"]
                app.storage.user["first_name"] = response.json()["first_name"]
                app.storage.user["last_name"] = response.json()["last_name"]
                ui.navigate.to("/dashboard")

            ui.button("Sign in", on_click=submit_login, icon="login").props(
                "unelevated color=primary no-caps"
            ).classes("w-full")

            with ui.row().classes("w-full items-center justify-center gap-1"):
                ui.label("Don't have an account?").classes("text-sm text-grey-7")
                ui.button("Register", on_click=lambda: ui.navigate.to("/register")).props(
                    "flat dense color=primary no-caps"
                )



# ------------------------------------------------------------------
# GLOBAL STYLING
# ------------------------------------------------------------------

ui.add_css("""
    body {
        background: #f3f8fb;
        color: #0f172a;
        font-family: Inter, Roboto, Arial, sans-serif;
    }

    .nicegui-content {
        padding: 0 !important;
        background-color: #f3f8fb !important;

    }

    /* ----------------------------------------------------------
       Cards
       ---------------------------------------------------------- */

    .dashboard-card {
        background: white;
        border: 1px solid #e1e7ef;
        border-radius: 12px;
        box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
    }

    .stat-value {
        font-size: 30px;
        font-weight: 700;
        line-height: 1.1;
    }

    .stat-label {
        font-size: 15px;
        color: #64748b;
    }

    .section-title {
        font-size: 18px;
        font-weight: 700;
        color: #0f172a;
    }

    .muted {
        color: #64748b;
    }

    .recent-item:hover {
        background: #f8fafc;
    }

    .attention-card {
        background: #fff7f7;
        border: 1px solid #fecaca;
        border-radius: 12px;
    }

""", shared=True)


# ------------------------------------------------------------------
# REUSABLE COMPONENTS
# ------------------------------------------------------------------

def stat_card(
    title: str,
    value: str,
    icon: str,
    icon_color: str = "text-blue-600",
    change_pct: float | None = None,
) -> None:

    with ui.card().classes(
        "dashboard-card w-full min-h-[175px] p-6"
    ):

        with ui.row().classes(
            "w-full items-start justify-between"
        ):

            with ui.column().classes("gap-3"):

                ui.label(value).classes("stat-value")

                ui.label(title).classes("stat-label")

                if change_pct is not None:
                    if change_pct < 0:
                        trend_icon, trend_color = "trending_down", "bg-red-50 text-red-700"
                    elif change_pct > 0:
                        trend_icon, trend_color = "trending_up", "bg-green-50 text-green-700"
                    else:
                        trend_icon, trend_color = "trending_flat", "bg-gray-100 text-gray-700"

                    change_label = f"{change_pct:+.1f}%" if change_pct else "0.0%"
                    with ui.row().classes(
                        f"items-center gap-1 px-3 py-1 rounded-full {trend_color}"
                    ):
                        ui.icon(trend_icon).classes("text-sm")
                        ui.label(f"{change_label} vs. last month-end").classes(
                            "text-xs font-medium"
                        )

            with ui.element("div").classes(
                "bg-blue-50 rounded-xl "
                "w-14 h-14 flex items-center justify-center"
            ):

                ui.icon(icon).classes(
                    f"text-3xl {icon_color}"
                )


@ui.refreshable
def value_by_category_card(category_data) -> None:
    selected_categories = app.storage.user.get("selected_categories", {})
    if not selected_categories and category_data:
        selected_categories = {cat["name"]: True for cat in category_data}
        app.storage.user["selected_categories"] = selected_categories

    # Calculate total of ONLY the currently selected categories
    active_total = sum(
        cat["value"] for cat in category_data 
        if selected_categories.get(cat["name"], True)
    )

    # Explicit shared color palette for both chart slices and legend swatches
    colors = ["#5470c6", "#91cc75", "#334155", "#fac858", "#73c0de", "#3ba272"]

    with ui.card().classes("dashboard-card w-full p-6 h-full"):
        
        # Header
        with ui.row().classes("w-full items-center mb-2"):
            ui.label("Value by Category").classes("section-title")

        if not category_data:
            show_empty_state(
                "donut_large",
                "No values to chart yet",
                "Category totals appear here once your items have a value.",
                padding="py-20",
            )
            return

        # Main Layout: Chart on the left, Custom Legend on the right
        with ui.row().classes("w-full items-center justify-between gap-4"):
            
            # Chart container with center text overlay
            with ui.element('div').classes("relative w-[55%] h-[300px]"):
                
                # Build chart data with explicit matching colors
                chart_data = [
                    {
                        "value": cat["value"] if selected_categories.get(cat["name"], True) else 0,
                        "name": cat["name"],
                        "itemStyle": {"color": colors[idx % len(colors)]}
                    }
                    for idx, cat in enumerate(category_data)
                ]

                chart_options = {
                    "tooltip": {
                        "trigger": "item",
                        ":formatter": """(params) => {
                            const name = String(params.name).replace(/[&<>"']/g,
                                c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;',
                                       '"': '&quot;', "'": '&#39;'}[c]));
                            const amount = Number(params.value).toLocaleString('en-US', {
                                minimumFractionDigits: 2, maximumFractionDigits: 2
                            });
                            return name + ': $' + amount + ' (' + params.percent + '%)';
                        }""",
                    },
                    "series": [
                        {
                            "name": "Category Value",
                            "type": "pie",
                            "radius": ["48%", "72%"],
                            "center": ["50%", "50%"],
                            "avoidLabelOverlap": True,
                            "itemStyle": {
                                "borderColor": "#ffffff",
                                "borderWidth": 2,
                            },
                            "label": {"show": False},
                            "data": chart_data,
                        }
                    ],
                }
                
                ui.echart(chart_options).classes("w-full h-full absolute inset-0")
                
                # Center Text Overlay showing the active sum dynamically
                with ui.element('div').classes("absolute inset-0 flex flex-col items-center justify-center pointer-events-none"):
                    ui.label(f"${active_total:,.2f}").classes("text-xl font-bold text-slate-900")
                    ui.label("Total Value").classes("text-xs text-slate-500")

            # Custom Legend using the exact same `colors` array
            with ui.column().classes("w-[38%] gap-2 justify-center"):
                ui.label("CATEGORIES").classes("text-xs font-bold text-slate-400 uppercase tracking-wider mb-1")
                
                for idx, cat in enumerate(category_data):
                    name = cat["name"]
                    is_active = selected_categories.get(name, True)
                    color = colors[idx % len(colors)]
                    
                    def make_click(cat_name=name):
                        def toggle():
                            updated_selection = dict(
                                app.storage.user.get("selected_categories", {})
                            )
                            updated_selection[cat_name] = not updated_selection.get(
                                cat_name,
                                True,
                            )
                            app.storage.user["selected_categories"] = updated_selection
                            value_by_category_card.refresh()
                        return toggle

                    with ui.row().classes("items-center gap-2.5 cursor-pointer py-1.5 px-2 rounded-lg hover:bg-slate-50 transition-colors").on('click', make_click()):
                        opacity_class = "opacity-100" if is_active else "opacity-30"
                        ui.element('div').classes(f"w-3.5 h-3.5 rounded-[3px] {opacity_class}").style(f"background-color: {color};")
                        
                        text_class = "text-sm font-medium text-slate-700" if is_active else "text-sm font-medium text-slate-400 line-through"
                        ui.label(name).classes(text_class)



def recent_items_card(recent_items, inventory_id=None) -> None:

    with ui.card().classes(
        "dashboard-card w-full p-6 h-full"
    ):

        with ui.row().classes(
            "w-full items-center justify-between mb-2"
        ):

            ui.label("Recent Items").classes(
                "section-title"
            )

            ui.button(
                "View all",
                icon="chevron_right",
                on_click=lambda: ui.navigate.to("/inventory"),
            ).props(
                "flat color=primary no-caps"
            )

        if not recent_items:
            show_empty_state(
                "inventory_2",
                "No items yet",
                "Add your first item to start tracking what you own.",
                action_label="Add Item",
                action_icon="add",
                on_action=lambda: ui.navigate.to(f"/add-item/{inventory_id}"),
                padding="py-16",
            )
            return

        for index, item in enumerate(recent_items):
            with ui.row().classes(
                "recent-item w-full items-center "
                "justify-between py-3 px-2 rounded-lg"
            ):

                with ui.row().classes(
                    "items-center gap-3"
                ):

                    # Image or Fallback Icon Container
                    with ui.element("div").classes(
                        "w-11 h-11 bg-slate-100 "
                        "rounded-lg flex items-center "
                        "justify-center overflow-hidden"
                    ):
                        item_image = attachment_url(item.get("image") or item.get("image_url"))
                        if item_image:
                            ui.image(item_image).classes("w-full h-full object-cover")
                        else:
                            ui.icon(item.get("icon", "inventory_2")).classes(
                                "text-2xl text-slate-600"
                            )

                    with ui.column().classes("gap-0"):

                        ui.link(
                            item["name"],
                            f"/item/{item['public_id']}"
                        ).classes(
                            "text-sm font-semibold"
                        )

                        ui.label(
                            item["category"]
                        ).classes(
                            "text-xs muted"
                        )

                with ui.row().classes(
                    "items-center gap-4"
                ):

                    with ui.column().classes(
                        "items-end gap-0"
                    ):

                        ui.label(
                            f'${item["value"]:,.2f}'
                        ).classes(
                            "text-sm font-semibold"
                        )

                        ui.label(
                            item["date"]
                        ).classes(
                            "text-xs muted"
                        )

                    ui.button(
                        icon="more_vert",
                        on_click=lambda item_id=item.get('public_id'): ui.navigate.to(f"/edit-item/{item_id}")
                    ).props(
                        "flat round dense color=grey-7"
                    )

            if index < len(recent_items) - 1:
                ui.separator()


def attention_banner(dashboard_data) -> None:

    with ui.card().classes(
        "attention-card w-full p-5"
    ):

        with ui.row().classes(
            "w-full items-center justify-between"
        ):

            with ui.row().classes(
                "items-center gap-4"
            ):

                ui.icon(
                    "warning_amber"
                ).classes(
                    "text-4xl text-red-600"
                )

                with ui.column().classes("gap-0"):

                    ui.label(
                        f'{dashboard_data["items_needing_attention"]} '
                        "items need attention"
                    ).classes(
                        "text-red-700 font-bold text-base"
                    )

                    ui.label(
                        "These items have outdated valuations."
                    ).classes(
                        "text-sm text-slate-600"
                    )

            ui.button(
                "Review",
                icon="arrow_forward",
                on_click=lambda: ui.navigate.to("/valuations"),
            ).props(
                "flat color=primary no-caps"
            ).classes(
                "font-semibold"
            )


# ------------------------------------------------------------------
# PAGE LAYOUT
# ------------------------------------------------------------------
@ui.page("/")
async def root_page():
    await ui.context.client.connected()

    show_login_page(app.storage.user.pop("login_message", ""))

@ui.page("/dashboard")
async def dashboard_page():
    await ui.context.client.connected()
    cookies = app.storage.user.get("auth_cookies")

    if not cookies:
        ui.navigate.to("/")
        return

    build_app_shell(
        "Dashboard",
        username=app.storage.user.get("username", "User"),
    )

    with ui.column().classes(
        "dashboard-container page-content-frame "
        "items-center justify-center gap-3 p-8"
    ) as loading:
        ui.spinner(size="lg")
        ui.label("Loading dashboard...").classes("muted")

    await ui.context.client.connected()
    try:
        api_data = await run.io_bound(load_dashboard_data, cookies)
    except SessionExpired:
        end_session()
        return
    except PageLoadError as error:
        loading.delete()
        with ui.column().classes("dashboard-container page-content-frame p-7"):
            show_error_state(str(error), title="Dashboard unavailable")
        return

    loading.delete()

    dashboard_data = api_data["summary"]
    category_data = api_data["category_data"]
    recent_items = api_data["recent_items"]
    inventory_id = api_data.get("inventory_id")

    # --------------------------------------------------------------
    # MAIN DASHBOARD CONTENT
    # --------------------------------------------------------------

    with ui.column().classes(
        "dashboard-container page-content-frame p-7 gap-5"
    ):

        # Dashboard title
        with ui.row().classes(
            "w-full items-center justify-between"
        ):

            with ui.column().classes("gap-0"):

                ui.label(
                    "Dashboard"
                ).classes(
                    "text-4xl font-bold tracking-tight"
                )

                ui.label(
                    "Your collection at a glance"
                ).classes(
                    "text-base muted"
                )

            ui.button(
                "Add Item",
                icon="add",
                on_click=lambda: ui.navigate.to(f"/add-item/{inventory_id}")
            ).props(
                "unelevated color=primary no-caps"
            ).classes(
                "px-5 py-2 rounded-lg"
            )

        # ----------------------------------------------------------
        # SUMMARY CARDS
        # ----------------------------------------------------------

        with ui.grid(
            columns=3
        ).classes(
            "w-full gap-4 "
            "max-lg:grid-cols-1"
        ):

            stat_card(
                title="Total Items",
                value=f'{dashboard_data["total_items"]:,}',
                icon="inventory_2",
            )

            stat_card(
                title="Estimated Value",
                value=f'${dashboard_data["estimated_value"]:,.2f}',
                icon="payments",
                change_pct=dashboard_data.get("estimated_value_change_pct"),
            )

            stat_card(
                title="Purchase Value",
                value=f'${dashboard_data["purchase_value"]:,.2f}',
                icon="sell",
                change_pct=dashboard_data.get("purchase_value_change_pct"),
            )

        # ----------------------------------------------------------
        # CHART + RECENT ITEMS
        # ----------------------------------------------------------

        with ui.grid().classes(
            "w-full grid-cols-[1.05fr_1fr] "
            "gap-4 max-lg:grid-cols-1"
        ):

            value_by_category_card(category_data)

            recent_items_card(recent_items, inventory_id)

        # ----------------------------------------------------------
        # ATTENTION / REVIEW BANNER
        # ----------------------------------------------------------

        # "0 items need attention" is noise, so the banner only shows when it matters.
        if dashboard_data.get("items_needing_attention"):
            attention_banner(dashboard_data)
