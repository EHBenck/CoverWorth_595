from unittest import TestCase
from inventory_manager.pipeline.ebay_client import parse_listings
from inventory_manager.pipeline.poc_valuation import estimate
from decimal import Decimal
from inventory_manager.pipeline.schemas import Listing
from unittest.mock import patch
from inventory_manager.pipeline.ebay_client import fetch_ebay_item_specifics


class EbayConditionTests(TestCase):
    def test_new_and_used_estimates_exclude_other_conditions(self):
        title = "Apple iPhone 13 128GB"

        def summary(condition_id, price):
            return {
                "title": title,
                "conditionId": condition_id,
                "price": {"value": str(price), "currency": "USD"},
                "buyingOptions": ["FIXED_PRICE"],
            }

        rows = parse_listings({
            "itemSummaries": [
                summary("1000", 200),
                summary("1000", 220),
                summary("1000", 240),
                summary("1500", 1),
                summary("1750", 2),
                summary("3000", 100),
                summary("4000", 120),
                summary("5000", 140),
                summary("2000", 400),
                summary("2010", 450),
                summary("2020", 500),
                summary("2030", 550),
                summary("2500", 600),
            ],
        })

        for condition, expected in (("new", 220), ("used", 120)):
            with self.subTest(condition=condition):
                result = estimate(rows, title, want_condition=condition)
                self.assertEqual(result["n"], 3)
                self.assertEqual(result["estimate"], expected)
                self.assertEqual(
                    [row.condition for row in result["comparables"]],
                    [condition] * 3,
                )
    def test_new_out_of_catalog_item_excludes_used_and_open_box(self):
        title = "Logitech M185 Wireless Mouse"
        new_mice = [
            Listing(title, Decimal("12.99"), "new"),
            Listing(title, Decimal("14.49"), "new"),
            Listing(title, Decimal("15.99"), "new"),
        ]
        other_conditions = [
            Listing(title, Decimal("8.00"), "used"),
            Listing(title, Decimal("9.00"), "new_other"),
        ]

        wrong_model = Listing(
            "Logitech M317 Wireless Optical Mouse Many New Colors To Choose From M325 M185",
            Decimal("15.99"),
            "new",
        )
        
        new_mice + other_conditions + [wrong_model],
        result = estimate(
            new_mice + other_conditions,
            "Wireless Mouse Logitech M185",
            want_condition="new",
            item_name="Wireless Mouse",
            brand="Logitech",
            model_number="M185",
        )

        self.assertEqual(result["comparables"], new_mice)
        self.assertEqual(result["n"], 3)
        self.assertEqual(result["estimate"], 14.49)

    @patch("inventory_manager.pipeline.ebay_client.requests.get")
    def test_item_specifics_reads_battery_and_normalizes_condition(self, mock_get):
        mock_get.return_value.json.return_value = {
            "conditionId": "3000",
            "localizedAspects": [
                {"name": "Brand", "value": "DEWALT"},
                {"name": "Model", "value": "DCD771"},
                {"name": "MPN", "value": "none"},
                {"name": "Battery Included", "value": "No"},
            ],
        }

        result = fetch_ebay_item_specifics(
            "v1|840136262516|0", access_token="mock-token"
        )

        self.assertEqual(result["brand"], "DEWALT")
        self.assertEqual(result["model"], "DCD771")
        self.assertIsNone(result["mpn"])
        self.assertEqual(result["condition"], "used")
        self.assertEqual(result["battery_included"], "no")
        self.assertTrue(
            mock_get.call_args.args[0].endswith("/v1%7C840136262516%7C0")
        )