import re
from functools import lru_cache
from pathlib import Path
from .features import features
import os

NON_COMPARABLE_TITLE = re.compile(
    r"\b(?:for parts|parts only|box only)\b",
    flags=re.IGNORECASE,
)

def is_hybrid_eligible(listing, want_condition):
    component = re.search(
        r"\b(?:extension wand|floor nozzle|power head|dust cup|stand and base plate)\b",
        listing.title,
        re.I,
    )
    included = re.search(r"\b(?:with|includes?|included)\b", listing.title, re.I)
    if component and not included:
        return False
    return (
        listing.price.is_finite()
        and listing.price > 0
        and listing.condition == want_condition
        and NON_COMPARABLE_TITLE.search(listing.title) is None
    )

@lru_cache(maxsize=1)
def load_comparable_model():
    import joblib

    default_path = Path(__file__).resolve().parents[1] / "model_artifacts" / "comparable_lr.joblib"
    configured_path = os.getenv("VALUATION_ML_MODEL_PATH")
    path = Path(configured_path) if configured_path else default_path
    return joblib.load(path)


def select_ml_comparables(rows, item_name, want_condition):
    candidates = [
        row for row in rows if is_hybrid_eligible(row, want_condition)
    ]
    if not candidates:
        return []

    artifact = load_comparable_model()
    model = artifact["model"]
    inputs = [
        features({
            "item_name": item_name,
            "listing_title": row.title,
            "condition": want_condition,
            "listing_condition": row.condition,
        })
        for row in candidates
    ]
    accept_column = model.classes_.tolist().index(1)
    scores = model.predict_proba(inputs)[:, accept_column]
    return [
        row for row, score in zip(candidates, scores)
        if score > artifact["threshold"]
    ]