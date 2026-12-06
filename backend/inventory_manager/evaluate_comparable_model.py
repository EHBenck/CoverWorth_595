import csv
import re
from statistics import mean
from pathlib import Path
from decimal import Decimal
from inventory_manager.pipeline.poc_valuation import estimate
from inventory_manager.pipeline.schemas import Listing
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import GroupKFold, cross_val_predict
from sklearn.ensemble import RandomForestClassifier
import argparse
import requests
from inventory_manager.pipeline.ebay_client import fetch_ebay_item_specifics
from inventory_manager.pipeline.poc_valuation import select_comparables, summarize_comparables
from inventory_manager.pipeline.features import features
from inventory_manager.pipeline.ml_comparables import is_hybrid_eligible, select_ml_comparables

parser = argparse.ArgumentParser()
parser.add_argument("--fetch-specifics", action="store_true")
parser.add_argument("--rules-baseline", action="store_true")
parser.add_argument("--logistic-baseline", action="store_true")
parser.add_argument("--forest-baseline", action="store_true")
parser.add_argument("--hybrid-baseline", action="store_true")
parser.add_argument("--threshold", type=float, default=0.5)
parser.add_argument("--pilot-holdout", action="store_true")
parser.add_argument("--expanded-holdout", action="store_true")
parser.add_argument("--fresh-holdout", action="store_true")
parser.add_argument("--hybrid-fallback", action="store_true")
args = parser.parse_args()

DATA_PATH = (
    Path(__file__).resolve().parent
    / "ground_truth"
    / "ground_truth_candidates_expanded_preview.csv"
)

def battery_status(item):
    for aspect in item.get("localizedAspects") or []:
        name = (aspect.get("name") or "").strip().casefold()
        if name == "battery included":
            value = (aspect.get("value") or "").strip().casefold()
            if value in {"yes", "no"}:
                return value
    return "unknown"

def evaluate_development(model=None, *, hybrid=False, threshold=0.5, evaluation_status="development"):
    by_product = {}
    path = DATA_PATH.with_name("comparable_evaluation.csv")

    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            decision = row["manual_decision"].strip().lower()
            if (
                row["evaluation_status"] == evaluation_status
                and row["target_condition"]
                and row["target_configuration"]
                and row["listing_condition"] == row["target_condition"]
                and decision in {"accept", "reject"}
            ):
                by_product.setdefault(row["target_product_name"], []).append(row)

    if not by_product:
        raise SystemExit("No reviewed listings match this split and its target conditions.")

    all_expected, all_predicted = [], []
    for product, rows in sorted(by_product.items()):
        if model is None:
            target = rows[0]
            listings = [
                Listing(
                    title=row["listing_title"],
                    price=Decimal(row["listing_price"]),
                    condition=row["listing_condition"],
                    listing_id=row["listing_id"],
                )
                for row in rows
            ]
            selected, _ = select_comparables(
                listings,
                product,
                want_condition=target["target_condition"],
                configuration=target["target_configuration"],
                item_name=product,
                brand=target["brand"],
                model_number=target["model_number"],
            )
            selected_ids = {listing.listing_id for listing in selected}
            predicted = [row["listing_id"] in selected_ids for row in rows]
        else:
            candidates = rows
            if hybrid:
                candidates = [
                    row for row in rows
                    if is_hybrid_eligible(
                        Listing(
                            title=row["listing_title"],
                            price=Decimal(row["listing_price"]),
                            condition=row["listing_condition"],
                        ),
                        row["target_condition"],
                    ) 
                ]
                print(f"{product}: filtered {len(rows) - len(candidates)} of {len(rows)}")

            inputs = [
                features({
                    "item_name": product,
                    "listing_title": row["listing_title"],
                    "condition": row["target_condition"],
                    "listing_condition": row["listing_condition"],
                })
                for row in candidates
            ]
            accept_column = model.classes_.tolist().index(1)
            scores = model.predict_proba(inputs)[:, accept_column] if inputs else []
            accepted_ids = {
                row["listing_id"]
                for row, score in zip(candidates, scores)
                if score > threshold
            }
            predicted = [row["listing_id"] in accepted_ids for row in rows]

        expected = [row["manual_decision"].strip().lower() == "accept" for row in rows]
        false_positives = sum(p and not e for e, p in zip(expected, predicted))
        false_negatives = sum(e and not p for e, p in zip(expected, predicted))
        print(f"{product}: {len(rows)} reviewed | FP={false_positives} | FN={false_negatives}")
        if evaluation_status in {"development", "provisional_holdout"}:
            chosen = [
                Listing(
                    title=row["listing_title"],
                    price=Decimal(row["listing_price"]),
                    condition=row["listing_condition"],
                    listing_id=row["listing_id"],
                )
                for row, keep in zip(rows, predicted)
                if keep
            ]
            summary = summarize_comparables(
                chosen, product, want_condition=rows[0]["target_condition"]
            )
            estimate_text = (
                "insufficient"
                if summary["estimate"] is None
                else f"${summary['estimate']:.2f}"
            )
            print(f"  Selected={len(chosen)} | After IQR={summary['n']} | Estimate={estimate_text}")
            print("  Selected IDs:", ", ".join(listing.listing_id for listing in chosen))
        all_expected.extend(expected)
        all_predicted.extend(predicted)

    print(classification_report(
                all_expected, all_predicted,
                labels=[False, True], target_names=["reject", "accept"], zero_division=0,
            ))
    
def holdout_metrics(outcomes):
    expected, predicted = zip(*outcomes)
    tn, fp, fn, tp = confusion_matrix(expected, predicted, labels=[False, True]).ravel()
    return {
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "recall": tp / (tp + fn) if tp + fn else 0.0,
        "F1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0,
        "accuracy": (tn + tp) / len(outcomes),
        "matrix": [[int(tn), int(fp)], [int(fn), int(tp)]],
    }


def print_holdout_metrics(label, outcomes):
    metrics = holdout_metrics(outcomes)
    matrix = metrics.pop("matrix")
    values = ", ".join(f"{name}={value:.4f}" for name, value in metrics.items())
    print(f"  {label} ({len(outcomes)} scored): {values}; matrix={matrix}")

def load_expanded_holdout(training_rows):
    paths = sorted(
        DATA_PATH.parent.glob("ground_truth_candidates_holdout_*_review.csv")
    )
    if len(paths) != 10:
        raise ValueError(f"Expected 10 holdout files, found {len(paths)}.")

    batches = {}
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = [
                row for row in csv.DictReader(file)
                if row["listing_id"].strip()
            ]
        if len(rows) != 30:
            raise ValueError(f"{path.name}: expected 30 candidates, found {len(rows)}.")
        batches[path.name] = rows

    listing_ids = [
        row["listing_id"].strip()
        for rows in batches.values()
        for row in rows
    ]
    if len(set(listing_ids)) != len(listing_ids):
        raise ValueError("Duplicate listing IDs in the expanded holdout.")

    training_ids = {row["listing_id"].strip() for row in training_rows}
    if training_ids.intersection(listing_ids):
        raise ValueError("A holdout listing also appears in the training data.")

    return batches

def load_fresh_holdout():
    targets = (
        ("epson_v600", "Epson", "V600", "Epson Perfection V600"),
        ("korg_volca_keys", "Korg", "Volca Keys", "Korg Volca Keys"),
        ("oxo_8718800", "OXO", "8718800", "OXO Brew 8718800"),
        ("tplink_ax55", "TP-Link", "AX55", "TP-Link Archer AX55"),
    )
    batches = []
    for slug, brand, model, product in targets:
        path = DATA_PATH.parent / f"ground_truth_candidates_fresh_{slug}_review.csv"
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = [
                dict(row, target_product=product, target_brand=brand, target_model=model)
                for row in csv.DictReader(file)
                if row["listing_id"].strip()
            ]
        if len(rows) != 30:
            raise ValueError(f"{path.name}: expected 30 listings, found {len(rows)}")
        batches.append(rows)
    return batches

def evaluate_expanded_holdout(*, fresh=False):
    with DATA_PATH.open(encoding="utf-8-sig", newline="") as file:
        training = [row for row in csv.DictReader(file) if row["include"] in {"yes", "no"}]

    batches = load_fresh_holdout() if fresh else list(load_expanded_holdout(training).values())
    ids = {row["listing_id"].strip() for rows in batches for row in rows}

    model = LogisticRegression().fit(
        [features(row) for row in training],
        [int(row["include"] == "yes") for row in training],
    )
    accept_column = model.classes_.tolist().index(1)
    holdout_name = "Fresh" if fresh else "Expanded"
    print(f"{holdout_name} holdout: {len(ids)} candidates, {len(training)} weak training labels, threshold > 0.50")
    print("Both methods use the same used-condition gate. Unresolved labels are excluded from scoring.")
    print("Confusion matrices: [[TN, FP], [FN, TP]]. Undefined accept metrics use zero.")

    methods = ("Rules", "Logistic Regression", "Hybrid") if fresh else ("Rules", "Logistic Regression")
    if args.hybrid_fallback:
        methods += ("Hybrid fallback",)
    for method in methods:
        full_pool, used_pool = [], []
        insufficient = 0
        print(f"\n{method}")
        for rows in batches:
            target = rows[0]
            product = target["target_product"]
            used = [
                Listing(row["title"], Decimal(row["price"]), row["condition"], row["listing_id"])
                for row in rows if row["condition"] == "used"
            ]
            if method in {"Rules", "Hybrid fallback"}:
                selected, _ = select_comparables(
                    used, product, item_name=product, brand=target["target_brand"],
                    model_number=target["target_model"],
                )
            if (
                method == "Hybrid fallback"
                and summarize_comparables(selected, product)["estimate"] is None
            ):
                selected = select_ml_comparables(used, product, "used")
            elif method in {"Logistic Regression", "Hybrid"}:
                candidates = used
                if method == "Hybrid":
                    candidates = [
                        listing for listing in used
                        if is_hybrid_eligible(listing, "used")
                    ]
                inputs = [
                    features({
                        "item_name": product, "listing_title": listing.title,
                        "condition": "used", "listing_condition": listing.condition,
                    })
                    for listing in candidates
                ]
                scores = model.predict_proba(inputs)[:, accept_column] if inputs else []
                selected = [listing for listing, score in zip(candidates, scores) if score > 0.50]

            selected_ids = {listing.listing_id for listing in selected}
            full, eligible = [], []
            print(f"\n{product}")
            for row in rows:
                decision = row["manual_decision"].strip().casefold()
                if decision not in {"accept", "reject"}:
                    print(f"  Unresolved: {row['listing_id']} | {row['manual_reason']}")
                    continue
                expected = decision == "accept"
                predicted = row["listing_id"] in selected_ids
                full.append((expected, predicted))
                if row["condition"] == "used":
                    eligible.append((expected, predicted))
                if expected != predicted:
                    error = "FN" if expected else "FP"
                    print(f"  {error}: {row['listing_id']} | {row['title']} | {row['url']}")
            full_pool.append(full)
            used_pool.append(eligible)
            print_holdout_metrics("Full pool", full)
            print_holdout_metrics("Used subset", eligible)

            summary = summarize_comparables(selected, product)
            decisions = {
                row["listing_id"]: row["manual_decision"].strip().casefold()
                for row in rows
            }
            final_decisions = [
                decisions[listing.listing_id] for listing in summary["comparables"]
            ]
            accepted = final_decisions.count("accept")
            rejected = final_decisions.count("reject")
            unresolved = len(final_decisions) - accepted - rejected
            print(
                f"  After IQR review: {accepted} accepted, "
                f"{rejected} rejected, {unresolved} unresolved"
            )
            estimate = summary["estimate"]
            insufficient += estimate is None
            price = "insufficient" if estimate is None else f"${estimate:.2f}"
            print(f"  Selected={len(selected)} | After IQR={summary['n']} | Estimate={price}")

        print(f"\n{method} aggregate")
        for label, pool in (("Full pool", full_pool), ("Used subset", used_pool)):
            print_holdout_metrics(label, [outcome for product_rows in pool for outcome in product_rows])
            scores = [holdout_metrics(product_rows) for product_rows in pool]
            macro = ", ".join(
                f"{metric}={mean(row[metric] for row in scores):.4f}"
                for metric in ("precision", "recall", "F1", "accuracy")
            )
            print(f"  {label} product macro: {macro}")
        print(f"  Insufficient comparables: {insufficient}/{len(batches)}")


def main():
    if args.fresh_holdout:
        evaluate_expanded_holdout(fresh=True)
        return

    if args.expanded_holdout:
        evaluate_expanded_holdout()
        return
    
    evaluation_status = (
        "provisional_holdout" if args.pilot_holdout else "development"
    )
    
    if args.rules_baseline:
        evaluate_development(evaluation_status=evaluation_status)
        return
    
    if args.logistic_baseline or args.forest_baseline or args.hybrid_baseline:
        with DATA_PATH.open(encoding="utf-8-sig", newline="") as file:
            training_rows = [
                row for row in csv.DictReader(file) if row["include"] in {"yes", "no"}
            ]
        if args.forest_baseline:
            model = RandomForestClassifier(n_estimators=100, random_state=42)
        else:
            model = LogisticRegression()

        model.fit(
            [features(row) for row in training_rows],
            [int(row["include"] == "yes") for row in training_rows],
        )
        evaluate_development(model, hybrid=args.hybrid_baseline, threshold=args.threshold, evaluation_status=evaluation_status)
        return

    with DATA_PATH.open(encoding="utf-8-sig", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row["include"] in {"yes", "no"}]

    inputs = [features(row) for row in rows]
    labels = [int(row["include"] == "yes") for row in rows]
    products = [row["item_name"] for row in rows]

    print(f"Listings: {len(rows)} | Products: {len(set(products))}")
    predictions = cross_val_predict(
        LogisticRegression(),
        inputs,
        labels,
        groups=products,
        cv=GroupKFold(n_splits=5),
    )
    print(classification_report(
        labels,
        predictions,
        labels=[0, 1],
        target_names=["reject", "accept"],
        zero_division=0,
    ))

    model = LogisticRegression().fit(inputs, labels)
    review_path = DATA_PATH.with_name(
        "ground_truth_candidates_hll2350dw_review.csv"
    )

    with review_path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            decision = row["manual_decision"].strip().lower()
            if decision not in {"accept", "reject"}:
                continue

            listing_condition = row["condition"].strip().lower()
            sample = {
                "item_name": "Brother HL-L2350DW Laser Printer",
                "listing_title": row["title"],
                "condition": "used",
                "listing_condition": listing_condition,
            }
            score = model.predict_proba([features(sample)])[0, 1]
            model_matches = re.search(
                r"\bhl[\s-]*l2350dw\b", row["title"], re.IGNORECASE
            ) is not None
            keep = listing_condition == "used" and model_matches and score >= 0.5
            expected = decision == "accept" and listing_condition == "used"

            if keep != expected:
                outcome = "False match" if keep else "Missed"
                print(f"{outcome} | score={score:.2f} | {row['title']}")
        
    
    print("\nDeWalt DCD771 | Used")
    dewalt_path = DATA_PATH.with_name(
        "ground_truth_candidates_dcd771_review.csv"
    )
    with dewalt_path.open(encoding="utf-8-sig", newline="") as file:
        reviewed = [
            row for row in csv.DictReader(file)
            if row["manual_decision"].strip().lower() in {"accept", "reject"}
        ]

    listings = [
        Listing(
            row["title"], Decimal(row["price"]),
            row["condition"].strip().lower(), row["listing_id"], row["url"],
        )
        for row in reviewed
    ]
    accepted_ids = {
        row["listing_id"] for row in reviewed
        if row["manual_decision"].strip().lower() == "accept"
        and row["condition"].strip().lower() == "used"
    }

    result = estimate(
        listings,
        "Cordless Drill DeWalt DCD771",
        want_condition="used",
        item_name="Cordless Drill",
        brand="DeWalt",
        model_number="DCD771",
    )


    rules_ids = {listing.listing_id for listing in result["comparables"]}
    hybrid_ids = set()
    for listing in result["comparables"]:
        sample = {
            "item_name": "DeWalt DCD771 Cordless Drill",
            "listing_title": listing.title,
            "condition": "used",
            "listing_condition": listing.condition,
        }
        score = model.predict_proba([features(sample)])[0, 1]
        if score >= 0.5:
            hybrid_ids.add(listing.listing_id)
        print(f"{listing.listing_id} | score={score:.2f} | {listing.title}")

        no_battery_ids = {
        row["listing_id"] for row in reviewed
        if (row.get("battery_included") or "").strip().lower() == "no"
    }
    battery_checked_ids = hybrid_ids - no_battery_ids

    for method, kept_ids in (
        ("Rules", rules_ids),
        ("Rules + ML", hybrid_ids),
        ("Rules + ML + battery check", battery_checked_ids),
    ):
        print(
            f"{method}: {len(kept_ids & accepted_ids)} correct matches, "
            f"{len(kept_ids - accepted_ids)} false matches, "
            f"{len(accepted_ids - kept_ids)} missed"
        )

    if args.fetch_specifics:
            api_no_battery_ids = set()
            statuses = {"yes": 0, "no": 0, "unknown": 0, "unavailable": 0}
    
            for listing in result["comparables"][:10]:
                try:
                    details = fetch_ebay_item_specifics(listing.listing_id)
                    status = details["battery_included"]
                except requests.RequestException:
                    status = "unavailable"
    
                statuses[status] += 1
                if status == "no":
                    manual = "accept" if listing.listing_id in accepted_ids else "reject"
                    print(f"eBay says no | manual={manual} | {listing.listing_id} | {listing.title}")
                if status == "no":
                    api_no_battery_ids.add(listing.listing_id)
    
            api_kept_ids = rules_ids - api_no_battery_ids
            print(f"eBay battery fields: {statuses}")
            print(
                f"Rules + eBay specifics: "
                f"{len(api_kept_ids & accepted_ids)} correct matches, "
                f"{len(api_kept_ids - accepted_ids)} false matches, "
                f"{len(accepted_ids - api_kept_ids)} missed"
            )
if __name__ == "__main__":
    main()