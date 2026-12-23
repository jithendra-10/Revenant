"""Offline benchmark: does a trained model find card fraud better than a rule?

Data: 284,807 real European card payments from two days in 2013, 492 of them
fraud (https://www.openml.org/d/1597; Dal Pozzolo et al., CIDM 2015). Its
columns are anonymised (V1 to V28), so provider webhooks cannot fill them: this
model cannot make live decisions, and services/fraud.py does not use it. The
data has no customer or card id either, so of our live rules only the one about
the amount can be compared here.

Run from backend/:
  pip install -r requirements-ml.txt
  python -m app.evaluation.fraud_benchmark creditcard.arff
"""
import hashlib
import json
import sys

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

MD5 = "178bcf9bb1f31a3dfe12d0e577884add"  # given by OpenML
SEED = 42
REVIEW_COST = 5.0  # euros for a person to look at one payment; an assumption
AMOUNT = -1  # the last feature column


def load(path: str) -> tuple[np.ndarray, np.ndarray]:
    with open(path, "rb") as file:
        raw = file.read()
    if hashlib.md5(raw).hexdigest() != MD5:
        raise SystemExit("This is not the expected file: its MD5 is different")
    text = raw.decode()
    body = text[text.lower().index("@data") + 5 :].replace("'", "").strip().splitlines()
    table = np.loadtxt(body, delimiter=",")
    # Exact copies could land in both the training and the test part.
    _, first = np.unique(table, axis=0, return_index=True)
    table = table[np.sort(first)]
    table = table[np.argsort(table[:, 0], kind="stable")]  # by time
    return table[:, 1:-1], table[:, -1].astype(int)  # without the time itself


def cost(y: np.ndarray, amount: np.ndarray, flagged: np.ndarray) -> float:
    """Fraud that was let through, plus the work of reviewing what was flagged."""
    return float(amount[(y == 1) & ~flagged].sum() + REVIEW_COST * flagged.sum())


def cheapest_threshold(y: np.ndarray, amount: np.ndarray, scores: np.ndarray) -> float:
    order = np.argsort(-scores, kind="stable")
    caught = np.cumsum(np.where(y == 1, amount, 0.0)[order])
    costs = amount[y == 1].sum() - caught + REVIEW_COST * np.arange(1, len(y) + 1)
    # Payments with the same score are flagged together.
    ends = np.append(np.diff(scores[order]) != 0, True)
    return float(scores[order][ends][np.argmin(costs[ends])])


def pr_auc_interval(y: np.ndarray, scores: np.ndarray) -> list[float]:
    rng = np.random.default_rng(SEED)
    values = []
    for _ in range(200):
        pick = rng.integers(0, len(y), len(y))
        values.append(average_precision_score(y[pick], scores[pick]))
    return [round(float(v), 3) for v in np.percentile(values, [2.5, 97.5])]


def main(path: str) -> dict:
    x, y = load(path)
    # Learn from the past, judge on the future: a random split would be too kind.
    a, b = int(len(y) * 0.6), int(len(y) * 0.8)
    train, tune, test = slice(0, a), slice(a, b), slice(b, None)

    models = {
        "logistic_regression": make_pipeline(
            StandardScaler(), LogisticRegression(class_weight="balanced", max_iter=1000)
        ),
        "random_forest": RandomForestClassifier(
            n_estimators=150, min_samples_leaf=2, n_jobs=4, random_state=SEED
        ),
        "gradient_boosting": HistGradientBoostingClassifier(
            learning_rate=0.05, max_iter=200, class_weight="balanced", early_stopping=False, random_state=SEED
        ),
    }
    scorers = {"amount_rule": lambda part: part[:, AMOUNT]}
    for name, model in models.items():
        model.fit(x[train], y[train])
        scorers[name] = lambda part, model=model: model.predict_proba(part)[:, 1]

    amount = x[:, AMOUNT]
    results = {}
    for name, score in scorers.items():
        # The threshold and the choice of model use the tuning part. The test
        # part is only looked at to report.
        tuning = score(x[tune])
        threshold = cheapest_threshold(y[tune], amount[tune], tuning)
        scores = score(x[test])
        flagged = scores >= threshold
        hits = int((flagged & (y[test] == 1)).sum())
        results[name] = {
            "tuning_pr_auc": round(float(average_precision_score(y[tune], tuning)), 3),
            "pr_auc": round(float(average_precision_score(y[test], scores)), 3),
            "pr_auc_95": pr_auc_interval(y[test], scores),
            "flagged": int(flagged.sum()),
            "false_alarms": int(flagged.sum()) - hits,
            "precision": round(hits / flagged.sum(), 3) if flagged.any() else None,
            "recall": round(hits / int(y[test].sum()), 3),
            "cost_eur": round(cost(y[test], amount[test], flagged)),
        }
    return {
        "rows": len(y),
        "frauds": int(y.sum()),
        "parts": {
            name: {"rows": len(y[part]), "frauds": int(y[part].sum())}
            for name, part in (("train", train), ("tune", tune), ("test", test))
        },
        "review_cost_eur": REVIEW_COST,
        "chosen_model": max(models, key=lambda name: results[name]["tuning_pr_auc"]),
        "cost_without_any_check_eur": round(cost(y[test], amount[test], np.zeros(len(y[test]), bool))),
        "test_results": results,
    }


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1]), indent=2))
