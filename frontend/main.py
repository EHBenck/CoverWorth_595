import os
from pathlib import Path

from dotenv import load_dotenv
#TEST COMMIT FOR GITHUB ACTIONS
# Load configuration before page modules cache BACKEND_URL at import time.
# Existing process environment variables keep precedence over the local file.
load_dotenv(Path(__file__).resolve().parent / ".env")

from nicegui import ui
from utilities.attachments import register_attachment_routes

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")

# Import all page modules to register their @ui.page() decorators
from pages.dashboard import dashboard_page
from pages.add_item import add_item_page
from pages.edit_item import edit_item_page
from pages.inventory import inventory_page
from pages.valuations import valuations_page
from pages.reports import reports_page
from pages.categories import categories_page
from pages.register import register_page
from pages.settings import settings_page
from pages.item_detail import item_detail_page

register_attachment_routes()

ui.run(
    host=os.getenv("NICEGUI_HOST", "127.0.0.1"),
    port=int(os.getenv("NICEGUI_PORT", "8080")),
    title="CoverWorth",
    favicon="📦",
    storage_secret=os.getenv(
        "NICEGUI_STORAGE_SECRET",
        "coverworth-development-storage-secret",
    ),
    reload=os.getenv("NICEGUI_RELOAD", "").strip().lower() == "true",
)
