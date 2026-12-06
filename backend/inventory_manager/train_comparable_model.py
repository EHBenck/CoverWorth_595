import csv
from hashlib import sha256
from pathlib import Path

import joblib
import sklearn
from sklearn.linear_model import LogisticRegression

from inventory_manager.pipeline.features import features


ROOT = Path(__file__).resolve().parent
TRAINING_CSV = ROOT / "ground_truth" / "ground_truth_candidates_expanded_preview.csv"
MODEL_PATH = ROOT / "model_artifacts" / "comparable_lr.joblib"


def main():
    with TRAINING_CSV.open(encoding="utf-8-sig", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row["include"] in {"yes", "no"}]

    model = LogisticRegression().fit(
        [features(row) for row in rows],
        [int(row["include"] == "yes") for row in rows],
    )

    MODEL_PATH.parent.mkdir(exist_ok=True)
    joblib.dump(
        {
            "model": model,
            "model_version": "comparable-lr-v1",
            "feature_version": 1,
            "threshold": 0.50,
            "sklearn_version": sklearn.__version__,
            "training_rows": len(rows),
            "training_sha256": sha256(TRAINING_CSV.read_bytes()).hexdigest(),
        },
        MODEL_PATH,
    )
    print(f"Saved model trained on {len(rows)} listings to {MODEL_PATH}")


if __name__ == "__main__":
    main()