"""
URL configuration for coverworth_backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.db import connection
from django.http import JsonResponse
from django.urls import path
from myapp.models import Item
from myapp import views

def health_check(request):
    """Verify Django and the database are connected."""

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()

        item_count = Item.objects.count()

    except Exception as e:
        return JsonResponse(
            {
                "status": "error",
                "database": "disconnected",
                "message": "CoverWorth backend cannot reach the database",
                "detail": str(e),
            },
            status=503,
        )

    return JsonResponse(
        {
            "status": "ok",
            "database": "connected",
            "message": "CoverWorth backend, schema, and database are connected",
            "item_rows": item_count,
        }
    )


def home(request):
    return JsonResponse(
        {
            "message": "CoverWorth backend is running",
            "health": "/api/health/",
            "dashboard": "/api/dashboard/",
            "items": "/api/items/",
        }
    )


urlpatterns = [
    path("", home, name="home"),
    path("admin/", admin.site.urls),
    path('api/inventory/<uuid:inventory_id>/', views.inventory_detail_api, name='inventory_detail_api'),
    path('api/inventory/<uuid:inventory_id>/add-item/', views.add_item_api, name='add_item_api'),
    path('api/item/<uuid:item_id>/', views.item_detail_api, name='item_detail_api'),
    path('api/item/<uuid:item_id>/edit/', views.edit_item_api, name='edit_item_api'),
    path('api/item/<uuid:item_id>/archive/', views.item_archive_api, name='item_archive_api'),
    path('api/item/<uuid:item_id>/restore/', views.item_restore_api, name='item_restore_api'),
    path('api/item/<uuid:item_id>/attachments/', views.item_attachments_api, name='item_attachments_api'),
    path('api/attachment/<uuid:attachment_id>/', views.attachment_detail_api, name='attachment_detail_api'),
    path('api/attachment/<uuid:attachment_id>/file/', views.attachment_file_api, name='attachment-file'),
    path("api/attachment/<uuid:attachment_id>/primary/", views.attachment_primary_api, name="attachment-primary"),
    path("api/health/", health_check, name="health-check"),
    path("api/auth/csrf/", views.auth_csrf, name="auth-csrf"),
    path("api/auth/login/", views.auth_login, name="auth-login"),
    path("api/auth/register/", views.auth_register, name="auth-register"),
    path("api/auth/logout/", views.auth_logout, name="auth-logout"),
    path("api/account/", views.account_api, name="account-api"),
    path("api/account/password/", views.change_password_api, name="change-password-api"),
    path("api/account/delete/", views.delete_account_api, name="delete-account-api"),
    path("api/dashboard/", views.dashboard_summary, name="dashboard-summary"),
    path("api/items/", views.item_list, name="item-list"),
    path("api/inventory/<uuid:inventory_id>/categories/", views.category_list_api, name="category-list-api"),
    path("api/inventory/<uuid:inventory_id>/locations/", views.location_list_api, name="location-list-api"),
    path("api/location/<uuid:location_id>/", views.location_detail_api, name="location-detail-api"),
    path("api/category/<uuid:category_id>/", views.category_detail_api, name="category-detail-api"),
    path("api/inventories/", views.inventories_api, name="inventories-api"),
    path("api/inventories/select/", views.select_inventory_api, name="select-inventory-api"),
    path("api/item/<uuid:item_id>/valuation/", views.item_valuation_api, name="item-valuation-api"),
    path("api/item/<uuid:item_id>/valuation/accept/", views.accept_valuation_api, name="accept_valuation_api"),
    path("api/item/<uuid:item_id>/valuation/undo/", views.undo_valuation_api, name="undo-valuation-api"),
    path("api/item/<uuid:item_id>/valuation/history/", views.item_valuation_history_api, name="item-valuation-history-api"),
    path("api/item/<uuid:item_id>/valuation/exclude/", views.exclude_valuation_comparable_api, name="exclude-valuation-comparable-api"),
    path("api/valuation/category-suggestions/", views.ebay_category_suggestions_api),
    path("api/inventories/<uuid:inventory_id>/", views.update_inventory_api, name="update-inventory-api"),
    path("api/inventories/<uuid:inventory_id>/archive/", views.archive_inventory_api, name="archive-inventory-api"),
    path("api/reports/csv/", views.csv_report_api, name="csv-report-api"),
    path("api/reports/pdf/", views.pdf_report_api, name="pdf-report-api"),

]