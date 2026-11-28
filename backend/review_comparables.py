import argparse
import csv
from decimal import Decimal
from pathlib import Path
from statistics import median

from inventory_manager.pipeline.ebay_client import search_ebay
from inventory_manager.pipeline.poc_valuation import estimate
from inventory_manager.pipeline.schemas import Listing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["capture", "compare"])
    parser.add_argument("csv_path", type=Path)
    parser.add_argument("--name", required=True)
    parser.add_argument("--brand", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--condition", choices=["new", "used"], default="used")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    query = " ".join(part for part in (args.name, args.brand, args.model) if part)
    path = args.csv_path

    if args.action == "capture":
        if path.exists():
            parser.error(f"{path} already exists. Choose a new filename.")
        rows = search_ebay(query)[:args.limit]
        if not rows:
            raise SystemExit("eBay returned no candidates.")
        with path.open("x", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow([
                "title", "price", "condition", "listing_id", "url",
                "manual_decision", "manual_reason",
            ])
            for row in rows:
                writer.writerow([
                    row.title, row.price, row.condition, row.listing_id,
                    row.url, "", "",
                ])
        print(f"Saved {len(rows)} candidates to {path}")
        return

    with path.open(encoding="utf-8-sig", newline="") as file:
        candidates = list(csv.DictReader(file))

    listings = []
    decisions = {}
    accepted_prices = []
    for row in candidates:
        decision = row["manual_decision"].strip().lower()
        if decision not in {"accept", "reject"}:
            continue
        listing_id = row["listing_id"].strip()
        if not listing_id or listing_id in decisions:
            parser.error("Reviewed rows need distinct, nonempty listing IDs.")
        condition = row["condition"].strip().lower()
        price = Decimal(row["price"])
        listings.append(Listing(
            row["title"], price, condition, listing_id, row["url"],
        ))
        accepted = decision == "accept" and condition == args.condition
        decisions[listing_id] = accepted
        if accepted:
            accepted_prices.append(price)

    if not listings:
        raise SystemExit("Mark rows accept or reject, save the CSV, and rerun.")

    result = estimate(
        listings, query, want_condition=args.condition, item_name=args.name,
        brand=args.brand, model_number=args.model,
    )
    selected = {row.listing_id for row in result["comparables"]}
    print(f"Reviewed {len(listings)} of {len(candidates)} candidates.")
    print(f"Manual accepts for {args.condition}: {len(accepted_prices)}")
    print(f"Estimator kept: {result['n']}")
    for row in listings:
        if decisions[row.listing_id] and row.listing_id not in selected:
            print("Missed:", row.title)
        if not decisions[row.listing_id] and row.listing_id in selected:
            print("False match:", row.title)

    value = result["estimate"]
    print(f"Estimate: ${value:.2f}" if value is not None else result["message"])
    if len(accepted_prices) >= 3:
        reference = median(accepted_prices)
        print(f"Manual asking-price median: ${reference:.2f}")
        if value is not None:
            difference = abs(Decimal(str(value)) - reference)
            print(f"Absolute difference: ${difference:.2f}")


if __name__ == "__main__":
    main()