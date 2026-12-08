from decimal import Decimal
from unittest import TestCase

from inventory_manager.pipeline.poc_valuation import estimate
from inventory_manager.pipeline.schemas import Listing


class ComparableFallbackTests(TestCase):
    def test_three_comparables_need_two_sellers_when_all_are_known(self):
        for listing in self.complete_units:
            listing.seller_username = "vacuum-shop"

        result = self.estimate_shark(self.complete_units)
        self.assertEqual(result["n"], 3)
        self.assertIsNone(result["estimate"])
        self.assertIn("one seller", result["message"])

        self.complete_units[-1].seller_username = "another-seller"
        result = self.estimate_shark(self.complete_units)
        self.assertEqual(result["n"], 3)
        self.assertEqual(result["estimate"], 70)
    def setUp(self):
        self.complete_units = [
            Listing("Shark NV352 Navigator Lift-Away Upright Vacuum", Decimal("60"), "used"),
            Listing("Shark Navigator Lift-Away NV352 Upright Vacuum", Decimal("70"), "used"),
            Listing("Navigator Lift-Away Shark Upright Vacuum NV352", Decimal("80"), "used"),
        ]
        self.other_listings = [
            Listing(
                "Shark Navigator Lift-Away NV350 NV351 NV352 Motor Body Assembly OEM",
                Decimal("21.24"),
                "used",
            ),
            Listing("Shark NV360 Navigator Lift-Away Upright Vacuum", Decimal("50"), "used"),
            Listing("Shark NV352 Navigator Lift-Away Upright Vacuum", Decimal("120"), "new"),
            Listing("SHARK NAVIGATOR NV352 LIFT-AWAY LIFT-AWAY DELUXE PARTS "
                    "NV350 NV351 NV355 NV360",
                    Decimal("39.99"),
                    "used",
            ),
        ]

    def estimate_shark(self, rows):
        return estimate(
            rows,
            "Shark Navigator Lift-Away Shark NV352",
            item_name="Shark Navigator Lift-Away",
            brand="Shark",
            model_number="NV352",
        )

    def test_two_complete_units_are_insufficient(self):
        result = self.estimate_shark(self.complete_units[:2] + self.other_listings)

        self.assertEqual(result["comparables"], self.complete_units[:2])
        self.assertIsNone(result["estimate"])
        self.assertEqual(
            result["message"],
            "Found 2 matching used listings. At least 3 are needed for an estimate.",
        )

    def test_three_complete_units_produce_a_median(self):
        result = self.estimate_shark(self.complete_units + self.other_listings)

        self.assertEqual(result["comparables"], self.complete_units)
        self.assertEqual(result["estimate"], 70)

    def test_broad_name_asks_for_more_details(self):
        result = estimate(self.complete_units, "vacuum", item_name="vacuum")

        self.assertIsNone(result["estimate"])
        self.assertEqual(result["n"], 0)
        self.assertIn("Add a brand and model number", result["message"])

    def test_dell_monitors_with_or_without_stands_are_comparable(self):
        with_stand = Listing(
            "Dell P2422H 24-inch Full HD IPS Monitor with Original Stand",
            Decimal("65.00"),
            "used",
        )
        without_stand = Listing(
            "Dell P2422H 23.8-inch Computer Monitor (No Stand)",
            Decimal("49.99"),
            "used",
        )

        stand_only = Listing(
            "Dell P2422H Monitor Stand (P2222H P2422HE U2422H U2422HE C2423H) USED",
            Decimal("16.73"),
            "used",
        )

        result = estimate(
            [with_stand, without_stand, stand_only],
            "Dell P2422H monitor",
            item_name="Dell Monitor",
            brand="Dell",
            model_number="P2422H",
        )

        self.assertEqual(result["comparables"], [with_stand, without_stand])
        self.assertIsNone(result["estimate"])

    def test_dcd771_accepts_kit_suffix_and_rejects_bare_tool(self):
        kit = Listing(
            "DeWalt DCD771C2 Cordless Drill Kit with Battery and Charger",
            Decimal("54.99"),
            "used",
        )
        bare_tool = Listing(
            "DeWalt DCD771 Cordless Drill Bare Tool Only",
            Decimal("29.99"),
            "used",
        )

        result = estimate(
            [kit, bare_tool],
            "Cordless Drill DeWalt DCD771",
            want_condition="used",
            item_name="Cordless Drill",
            brand="DeWalt",
            model_number="DCD771",
        )

        self.assertEqual(result["comparables"], [kit])
        self.assertEqual(result["n"], 1)
        self.assertIsNone(result["estimate"])
        
    def test_steelcase_leap_v2_matches_chair_title_variations(self):
        plural_title = Listing(
            "Steelcase Leap V2 Office Chairs",
            Decimal("200.00"),
            "used",
        )
        title_without_office = Listing(
            "Steelcase Leap V2 Chair Fully Loaded Fully Assembled In Box",
            Decimal("250.00"),
            "used",
        )

        result = estimate(
            [plural_title, title_without_office],
            "Office Chair Steelcase Leap V2",
            want_condition="used",
            item_name="Office Chair",
            brand="Steelcase",
            model_number="Leap V2",
        )

        self.assertEqual(
            result["comparables"],
            [plural_title, title_without_office],
        )
        self.assertEqual(result["n"], 2)
        self.assertIsNone(result["estimate"])