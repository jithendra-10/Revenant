"""Trains the recovery score for failed payments and decides if it may be used.

All data is SYNTHETIC: evaluation/dataset.py draws it from assumed recovery
rates. The test shows whether a model learns those rates better than the
hand-set weights know them. It cannot show how good it is on real customers.

Rules, fixed before the test part was looked at. The model replaces the
hand-set weights only if on the test part
  1. its Brier score is better, with the whole 95% interval on the good side
  2. Revenant recovers no less money with it, through the real safety gate

Run from backend/:
  pip install -r requirements-ml.txt
  python -m app.evaluation.recovery_training          # only report
  python -m app.evaluation.recovery_training --save   # also store the model
"""
import json
import sys

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, roc_auc_score

from app.config import Settings
from app.evaluation.dataset import SyntheticCase, generate_dataset
from app.evaluation.metrics import policy_metrics
from app.evaluation.policies import case_features
from app.evaluation.simulator import ground_truth_recoverable
from app.ml import pipeline_a_model as live

VERSION = "payment_failure_logistic_v2_synthetic"
# Different seeds, so the parts share no case. The console shows seed 42.
PARTS = {"train": (1001, 20_000), "tune": (1002, 10_000), "test": (1003, 20_000)}
INPUTS = [f"reason={r}" for r in live.REASONS] + [f"amount={b}" for b in live.AMOUNT_BANDS]


def table(cases: list[SyntheticCase]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Inputs, outcomes and hand-set scores. Paid cases are not predictions."""
    x, y, hand = [], [], []
    for case in cases:
        if case.already_paid:
            continue
        features = case_features(case)
        names = live.input_names(features)
        x.append([float(name in names) for name in INPUTS])
        y.append(ground_truth_recoverable(case))
        hand.append(live.score_by_hand(features).score)
    return np.array(x), np.array(y, dtype=float), np.array(hand)


def brier(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean((p - y) ** 2))


def calibration_error(y: np.ndarray, p: np.ndarray) -> float:
    """Average gap between predicted and real recovery, over ten score groups."""
    group = np.minimum((p * 10).astype(int), 9)
    return float(sum(abs(y[group == g].sum() - p[group == g].sum()) for g in range(10)) / len(y))


def difference_interval(y: np.ndarray, new: np.ndarray, old: np.ndarray) -> list[float]:
    """95% interval of the Brier difference; below zero means `new` is better."""
    gap = (new - y) ** 2 - (old - y) ** 2
    rng = np.random.default_rng(42)
    means = [gap[rng.integers(0, len(gap), len(gap))].mean() for _ in range(1000)]
    return [round(float(v), 4) for v in np.percentile(means, [2.5, 97.5])]


def lowest_score(cases: list[SyntheticCase], score) -> float:
    """The most careful limit among those that recover the most money."""
    steps = [round(0.05 * i, 2) for i in range(13)]
    net = {
        s: policy_metrics(cases, "revenant_hybrid", _settings(s), score)["net_recovered_amount"] for s in steps
    }
    return max(s for s in steps if net[s] == max(net.values()))


def _settings(lowest: float) -> Settings:
    # Without the .env file, so the result is the same on every machine.
    return Settings(_env_file=None, trained_abstain_threshold=lowest)


def other_worlds(x: np.ndarray, new: np.ndarray, old: np.ndarray, spread: float) -> float:
    """Share of 1,000 worlds in which the model still beats the hand-set
    weights, if the real rate of every reason differs from the assumed one."""
    rng = np.random.default_rng(42)
    reasons = x[:, : len(live.REASONS)]
    learned = np.array([new[reasons[:, i] == 1].mean() for i in range(len(live.REASONS))])
    wins = 0
    for _ in range(1000):
        logit = np.log(learned / (1 - learned)) + rng.normal(0, spread, len(learned))
        real = reasons @ (1 / (1 + np.exp(-logit)))
        wins += np.mean((new - real) ** 2) < np.mean((old - real) ** 2)
    return wins / 1000


def main() -> tuple[dict, dict]:
    cases = {name: generate_dataset(seed=seed, size=size) for name, (seed, size) in PARTS.items()}
    x, y, hand = {}, {}, {}
    for name, part in cases.items():
        x[name], y[name], hand[name] = table(part)

    logistic = LogisticRegression(max_iter=1000).fit(x["train"], y["train"])
    boosting = HistGradientBoostingClassifier(random_state=42).fit(x["train"], y["train"])
    by_reason = x["train"][:, : len(live.REASONS)]
    averages = (by_reason * y["train"][:, None]).sum(0) / by_reason.sum(0)

    predict = {
        "hand_set": lambda part: hand[part],
        "average_per_reason": lambda part: x[part][:, : len(live.REASONS)] @ averages,
        "logistic_regression": lambda part: logistic.predict_proba(x[part])[:, 1],
        "gradient_boosting": lambda part: boosting.predict_proba(x[part])[:, 1],
    }
    tuning = {name: round(brier(y["tune"], p("tune")), 4) for name, p in predict.items()}

    model = {
        "version": VERSION,
        "trained_on": {"data_type": "SYNTHETIC", "seed": PARTS["train"][0], "cases": len(y["train"])},
        "intercept": round(float(logistic.intercept_[0]), 6),
        "weights": {name: round(float(w), 6) for name, w in zip(INPUTS, logistic.coef_[0])},
    }

    def score(features):
        return live.score_with(model, features)

    stored = np.array([score(case_features(c)).score for c in cases["test"] if not c.already_paid])
    assert np.abs(stored - predict["logistic_regression"]("test")).max() < 1e-4, "stored weights differ"
    limit = lowest_score(cases["tune"], score)
    model["lowest_score_to_act"] = limit

    truth = y["test"]
    quality = {}
    for name, p in predict.items():
        scores = p("test")
        quality[name] = {
            "tuning_brier": tuning[name],
            "brier": round(brier(truth, scores), 4),
            "log_loss": round(float(log_loss(truth, scores)), 4),
            "calibration_error": round(calibration_error(truth, scores), 4),
            "auc": round(float(roc_auc_score(truth, scores)), 4),
        }

    money = {
        name: {
            key: result[key]
            for key in ("recovery_rate", "net_recovered_amount", "contacts_total", "abstention_rate", "safety_violation_total")
        }
        for name, result in {
            "hand_set": policy_metrics(cases["test"], "revenant_hybrid", _settings(limit), live.score_by_hand),
            "trained": policy_metrics(cases["test"], "revenant_hybrid", _settings(limit), score),
            "trained_with_old_limit": policy_metrics(cases["test"], "revenant_hybrid", _settings(0.40), score),
        }.items()
    }

    new = predict["logistic_regression"]("test")
    interval = difference_interval(truth, new, hand["test"])
    report = {
        "data_type": "SYNTHETIC",
        "cases": {name: len(part) for name, part in y.items()},
        "test_quality": quality,
        "brier_change_95": interval,
        "logistic_against_averages_95": difference_interval(truth, new, predict["average_per_reason"]("test")),
        "logistic_against_boosting_95": difference_interval(truth, new, predict["gradient_boosting"]("test")),
        "lowest_score_to_act": limit,
        "test_money": money,
        "still_better_if_rates_differ": {str(s): other_worlds(x["test"], new, hand["test"], s) for s in (0.25, 0.5, 1.0)},
        "use_the_model": interval[1] < 0
        and money["trained"]["net_recovered_amount"] >= money["hand_set"]["net_recovered_amount"],
    }
    return model, report


if __name__ == "__main__":
    trained, result = main()
    print(json.dumps(result, indent=2))
    if "--save" in sys.argv:
        if not result["use_the_model"]:
            raise SystemExit("Not saved: the hand-set weights stay")
        live.MODEL_FILE.write_bytes((json.dumps(trained, indent=2) + "\n").encode())
        print(f"Saved {live.MODEL_FILE}")
