"""CW86: repeatable, scoped development demo data."""

from decimal import Decimal
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from myapp.management.commands.seed_demo import DEMO_EMAIL, DEMO_USERNAME, demo_id
from myapp.models import Attachment, Category, Inventory, Item, Location, ValuationRun


@override_settings(DEBUG=True)
class DemoSeedCommandTests(TestCase):
    def setUp(self):
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))

    def seed(self, **kwargs):
        output = StringIO()
        with patch.dict("os.environ", {"COVERWORTH_DEMO_PASSWORD": "SeedPassword!482Secure"}):
            call_command("seed_demo", stdout=output, **kwargs)
        return output.getvalue()

    def test_creates_login_inventories_categories_locations_items_and_valuations(self):
        output = self.seed()
        self.assertIn("33 items, 3 archived items", output)
        user = get_user_model().objects.get(username=DEMO_USERNAME)
        self.assertEqual(user.email, DEMO_EMAIL)
        self.assertTrue(user.check_password("SeedPassword!482Secure"))
        self.assertEqual(Inventory.objects.filter(owner=user).count(), 3)
        self.assertEqual(Category.objects.filter(inventory__owner=user).count(), 10)
        self.assertEqual(Location.objects.filter(inventory__owner=user).count(), 17)
        self.assertEqual(Item.objects.filter(inventory__owner=user).count(), 33)
        self.assertEqual(ValuationRun.objects.filter(item__inventory__owner=user).count(), 27)

        for item in Item.objects.filter(inventory__owner=user).select_related(
            "inventory", "category", "location"
        ):
            self.assertEqual(item.category.inventory_id, item.inventory_id)
            self.assertEqual(item.location.inventory_id, item.inventory_id)
            self.assertIsNotNone(item.effective_value)
            self.assertTrue(item.notes)
            self.assertTrue(item.model_number.strip(), item.name)
            if item.model_number.startswith("DEMO-"):
                self.assertIn("demo identifier", item.notes)
            photo = item.attachments.get(is_primary=True)
            self.assertEqual(photo.mime_type, "image/jpeg")
            with photo.file.open("rb") as source:
                self.assertEqual(source.read(3), b"\xff\xd8\xff")
        for inventory in Inventory.objects.filter(owner=user):
            self.assertEqual(inventory.items.filter(is_archived=False, archived_at__isnull=True).count(), 10)
            self.assertEqual(inventory.items.filter(is_archived=True, archived_at__isnull=False).count(), 1)
            self.assertEqual(inventory.value_snapshots.count(), 1)
        rentals = Inventory.objects.get(public_id=demo_id("inventory", "rentals"))
        self.assertEqual(
            rentals.value_snapshots.get().purchase_value, Decimal("4660.00")
        )
        fridge = rentals.items.get(public_id=demo_id("item", "rentals", "fridge"))
        self.assertEqual(fridge.name, "Whirlpool Top-Freezer Refrigerator")
        self.assertIn("Unit A kitchen", fridge.notes)
        kitchen = Location.objects.get(public_id=demo_id("location", "rentals", "a-kitchen"))
        self.assertEqual(kitchen.path, "Unit A \u2192 Kitchen")
        for run in ValuationRun.objects.filter(item__inventory__owner=user):
            self.assertEqual(run.input_snapshot["demo_fixture"], True)
            self.assertEqual(run.algorithm_version, "demo-seed-v1")

    def test_rerun_restores_fixture_fields_without_duplicates_or_password_rotation(self):
        self.seed()
        user = get_user_model().objects.get(username=DEMO_USERNAME)
        first_password_hash = user.password
        original_ids = set(Item.objects.values_list("public_id", flat=True))
        target_id = demo_id("item", "business", "laptop")
        item = Item.objects.get(public_id=target_id)
        item.manual_value = None
        item.description = "changed in UI"
        item.save(update_fields=["manual_value", "description"])
        self.seed()
        user.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(user.password, first_password_hash)
        self.assertEqual(str(item.manual_value), "590.00")
        self.assertIn("charger", item.description)
        self.assertEqual(set(Item.objects.values_list("public_id", flat=True)), original_ids)
        self.assertEqual(ValuationRun.objects.count(), 27)
        self.assertEqual(Attachment.objects.count(), 36)

    def test_reset_drops_only_the_three_demo_inventories(self):
        self.seed()
        user = get_user_model().objects.get(username=DEMO_USERNAME)
        inventory = Inventory.objects.get(public_id=demo_id("inventory", "collection"))
        Item.objects.create(inventory=inventory, name="Additional testing item")
        custom = Inventory.objects.create(owner=user, name="My custom demo work")
        Item.objects.create(inventory=custom, name="Keep this")
        other_user = get_user_model().objects.create_user(username="a_real_user", password="Testpassword123!")
        unrelated = Inventory.objects.create(owner=other_user, name="Private inventory")
        Item.objects.create(inventory=unrelated, name="Do not touch")

        self.seed(reset=True)
        self.assertEqual(Item.objects.filter(inventory__owner=user).count(), 34)
        self.assertFalse(Item.objects.filter(name="Additional testing item").exists())
        self.assertTrue(Item.objects.filter(inventory=custom, name="Keep this").exists())
        self.assertTrue(Item.objects.filter(inventory=unrelated, name="Do not touch").exists())
        self.assertEqual(ValuationRun.objects.filter(item__inventory__owner=user).count(), 27)

    def test_preserves_legacy_demo_items_in_archived_inventory(self):
        user = get_user_model().objects.create_user(username=DEMO_USERNAME, email=DEMO_EMAIL)
        legacy = Inventory.objects.create(
            owner=user, name="Demo - Home & Personal", public_id=demo_id("inventory", "home")
        )
        item = Item.objects.create(inventory=legacy, name="Keep legacy item")
        self.seed()
        legacy.refresh_from_db()
        self.assertIsNotNone(legacy.archived_at)
        self.assertTrue(legacy.items.filter(pk=item.pk).exists())
        self.assertEqual(Inventory.objects.filter(owner=user, archived_at__isnull=True).count(), 3)

    def test_demo_trends_and_exports_follow_the_selected_inventory(self):
        self.seed()
        self.client.force_login(get_user_model().objects.get(username=DEMO_USERNAME))
        options = {"purchase_prices": "1", "current_values": "1", "serial_numbers": "1"}

        for slug, expected in (
            ("collection", (1.0, 0.0)),
            ("rentals", (-3.9, 3.5)),
            ("business", (2.6, 2.8)),
        ):
            with self.subTest(inventory=slug):
                session = self.client.session
                session["active_inventory_id"] = str(demo_id("inventory", slug))
                session.save()
                summary = self.client.get("/api/dashboard/").json()["summary"]
                self.assertEqual(summary["total_items"], 10)
                self.assertEqual(
                    (summary["estimated_value_change_pct"], summary["purchase_value_change_pct"]),
                    expected,
                )
                csv = self.client.get("/api/reports/csv/", options)
                self.assertEqual(csv.status_code, 200)
                self.assertIn(b"text/csv", csv["Content-Type"].encode())
                archived_item = Inventory.objects.get(
                    public_id=demo_id("inventory", slug)
                ).items.get(is_archived=True)
                self.assertNotIn(archived_item.name.encode(), csv.content)

                inventory_url = f"/api/inventory/{archived_item.inventory.public_id}/"
                archived = self.client.get(inventory_url, {"archived": "true"})
                archived_rows = archived.json()["items"]
                self.assertEqual(
                    [row["public_id"] for row in archived_rows],
                    [str(archived_item.public_id)],
                )
                self.assertTrue(archived_rows[0]["primary_photo_url"])

        self.assertIn(b"Dell P2422H Monitor", csv.content)
        self.assertNotIn(b"Whirlpool Top-Freezer Refrigerator", csv.content)
        pdf = self.client.get("/api/reports/pdf/", {**options, "photos": "1"})
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_alternate_photos_can_become_cover_and_survive_reseed(self):
        self.seed()
        self.client.force_login(get_user_model().objects.get(username=DEMO_USERNAME))
        selected_ids = []

        for slug, key in (("collection", "camera"), ("rentals", "fridge"), ("business", "printer")):
            item = Item.objects.get(public_id=demo_id("item", slug, key))
            self.assertEqual(item.attachments.count(), 2)
            alternate = item.attachments.get(public_id=demo_id("photo", slug, f"{key}-alternate"))
            self.assertFalse(alternate.is_primary)
            response = self.client.post(f"/api/attachment/{alternate.public_id}/primary/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(item.attachments.get(is_primary=True).pk, alternate.pk)
            inventory = self.client.get(f"/api/inventory/{item.inventory.public_id}/")
            row = next(row for row in inventory.json()["items"] if row["public_id"] == str(item.public_id))
            self.assertIn(str(alternate.public_id), row["primary_photo_url"])
            selected_ids.append(alternate.pk)

        self.seed()
        self.assertEqual(Attachment.objects.filter(pk__in=selected_ids, is_primary=True).count(), 3)
        self.assertEqual(Attachment.objects.count(), 36)

    @override_settings(DEBUG=False)
    def test_refuses_production_mode(self):
        with self.assertRaisesMessage(CommandError, "DEBUG=True"):
            self.seed()
        self.assertFalse(get_user_model().objects.filter(username=DEMO_USERNAME).exists())

    def test_refuses_to_repurpose_an_existing_account(self):
        get_user_model().objects.create_user(username=DEMO_USERNAME, email="private@example.org")
        with self.assertRaisesMessage(CommandError, "different or privileged account"):
            self.seed()
        self.assertFalse(Inventory.objects.exists())

    def test_first_run_generates_password_and_does_not_rotate_on_rerun(self):
        stdout = StringIO()
        with patch.dict("os.environ", {"COVERWORTH_DEMO_PASSWORD": ""}):
            call_command("seed_demo", stdout=stdout)
        prefix = "Generated demo password (shown once): "
        self.assertIn(prefix, stdout.getvalue())
        generated_password = stdout.getvalue().split(prefix, 1)[1].strip().splitlines()[0]
        user = get_user_model().objects.get(username=DEMO_USERNAME)
        self.assertTrue(user.check_password(generated_password))
        previous_hash = user.password
        stdout = StringIO()
        with patch.dict("os.environ", {"COVERWORTH_DEMO_PASSWORD": ""}):
            call_command("seed_demo", stdout=stdout)
        user.refresh_from_db()
        self.assertEqual(user.password, previous_hash)
        self.assertIn("password preserved", stdout.getvalue())
