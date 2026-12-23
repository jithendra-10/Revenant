"""Pipeline B abandonment-recovery model (spec 12.1).

Same approach as pipeline_a_model.py: a hand-calibrated logistic regression
baseline (documented coefficients, no training loop yet). A trained
gradient-boosted candidate is the documented P2 upgrade path.
"""
import math
from dataclasses import dataclass

from app.ml.features import PipelineBFeatures

MODEL_VERSION = "pipeline_b_logistic_v1"

_INTERCEPT = 0.05
_AMOUNT_BAND_WEIGHTS = {"low": 0.10, "medium": 0.0, "high": -0.30}
_PRIOR_ORDERS_WEIGHT = 0.12
_HAS_EMAIL_BONUS = 0.35
_NO_EMAIL_PENALTY = -0.40  # can't recover an order with no way to contact the customer
_TIME_DECAY_WEIGHT = -0.004  # longer since abandonment, less likely to still complete


@dataclass
class AbandonmentResult:
    score: float
    model_version: str
    feature_snapshot: dict
    missing_features: list[str]


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


def score(features: PipelineBFeatures) -> AbandonmentResult:
    z = _INTERCEPT
    z += _AMOUNT_BAND_WEIGHTS.get(features.amount_band, 0.0)
    z += _PRIOR_ORDERS_WEIGHT * min(features.customer_prior_orders, 5)
    z += _HAS_EMAIL_BONUS if features.has_customer_email else _NO_EMAIL_PENALTY
    z += _TIME_DECAY_WEIGHT * min(features.time_since_order_minutes, 240)

    probability = _sigmoid(z)
    if features.missing_features:
        probability = min(probability, 0.55)

    return AbandonmentResult(
        score=round(probability, 4),
        model_version=MODEL_VERSION,
        feature_snapshot=features.as_dict(),
        missing_features=features.missing_features,
    )
