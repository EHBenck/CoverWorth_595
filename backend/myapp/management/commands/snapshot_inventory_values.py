from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.utils.timezone import localdate

from myapp.models import Inventory, InventoryValueSnapshot, Item


class Command(BaseCommand):
    help = "Save dashboard totals for active inventories on the last day of the month."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        today = localdate()
        dry_run = options["dry_run"]
        if not dry_run and (today + timedelta(days=1)).day != 1:
            raise CommandError("Run this command on the last day of the month.")

        created_count = 0
        inventories = Inventory.objects.filter(archived_at__isnull=True)
        for inventory in inventories.iterator():
            estimated_value = Decimal("0.00")
            purchase_value = Decimal("0.00")

            items = Item.objects.filter(
                inventory=inventory,
                archived_at__isnull=True,
            )
            for item in items.iterator():
                estimated_value += item.effective_value or Decimal("0.00")
                purchase_value += item.purchase_amount or Decimal("0.00")

            if dry_run:
                self.stdout.write(
                    f"{inventory.name}: estimated ${estimated_value:,.2f}, "
                    f"purchase ${purchase_value:,.2f}"
                )
                continue

            _, created = InventoryValueSnapshot.objects.get_or_create(
                inventory=inventory,
                month_end=today,
                defaults={
                    "estimated_value": estimated_value,
                    "purchase_value": purchase_value,
                },
            )
            created_count += int(created)

        if dry_run:
            self.stdout.write("Dry run complete. No snapshots saved.")
        else:
            self.stdout.write(f"Saved {created_count} new snapshots for {today}.")