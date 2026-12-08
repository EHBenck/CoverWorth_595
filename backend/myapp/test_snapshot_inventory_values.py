from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from myapp.models import Inventory, InventoryValueSnapshot, Item


class SnapshotInventoryValuesTests(TestCase):
    def test_month_end_save_preserves_first_snapshot(self):
        owner = get_user_model().objects.create_user(username="snapshot-test")
        inventory = Inventory.objects.create(owner=owner, name="Office")
        item = Item.objects.create(
            inventory=inventory,
            name="Monitor",
            purchase_amount=Decimal("150.00"),
            manual_value=Decimal("100.00"),
        )
        month_end = date(2026, 12, 31)

        with patch(
            "myapp.management.commands.snapshot_inventory_values.localdate",
            return_value=month_end,
        ):
            call_command("snapshot_inventory_values", stdout=StringIO())
            item.manual_value = Decimal("90.00")
            item.save(update_fields=["manual_value"])
            call_command("snapshot_inventory_values", stdout=StringIO())

        snapshot = InventoryValueSnapshot.objects.get(
            inventory=inventory,
            month_end=month_end,
        )
        self.assertEqual(snapshot.estimated_value, Decimal("100.00"))
        self.assertEqual(snapshot.purchase_value, Decimal("150.00"))