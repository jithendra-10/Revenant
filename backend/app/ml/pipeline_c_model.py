"""Pipeline C mandate-recovery model (spec 12.1).

Same hand-calibrated logistic-baseline approach as Pipeline A/B.
"""
import math
from dataclasses import dataclass

from app.ml.features import PipelineCFeatures

MODEL_VERSION = "pipeline_c_logistic_v1"

_INTERCEPT = 0.10
_AMOUNT_BAND_WEIGHTS = {"low": 0.15, "medium": 0.0, "high": -0.25}
_PRIOR_CHARGES_WEIGHT = 0.10
_DAYS_SINCE_SUCCESS_WEIGHT = -0.01

# Keyword-based adjustment on the free-text failure_reason -- mirrors the
# root-cause rule table in services/root_cause.py so score and category agree.
_FAILURE_REASON_KEYWORDS: list[tuple[str, float]] = [
    ("expired", -0.20),
    ("invalid_card", -0.20),
    ("limit", -0.10),
    ("insufficient", -0.05),
    ("balance", -0.05),
]
_DEFAULT_FAILURE_REASON_WEIGHT = 0.30  # transient bank/auth/timeout issues recover well


@dataclass
class MandateRecoverabilityResult:
    score: float
    model_version: str
    feature_snapshot: dict
    missing_features: list[str]


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


def _failure_reason_weight(failure_reason: str | None) -> float:
    haystack = (failure_reason or "").lower()
    for needle, weight in _FAILURE_REASON_KEYWORDS:
        if needle in haystack:
            return weight
    return _DEFAULT_FAILURE_REASON_WEIGHT


def score(features: PipelineCFeatures) -> MandateRecoverabilityResult:
    z = _INTERCEPT
    z += _AMOUNT_BAND_WEIGHTS.get(features.amount_band, 0.0)
    z += _PRIOR_CHARGES_WEIGHT * min(features.prior_successful_charges, 5)
    z += _DAYS_SINCE_SUCCESS_WEIGHT * min(features.days_since_last_success, 60)
    z += _failure_reason_weight(features.failure_reason)

    probability = _sigmoid(z)
    if features.missing_features:
        probability = min(probability, 0.55)

    return MandateRecoverabilityResult(
        score=round(probability, 4),
        model_version=MODEL_VERSION,
        feature_snapshot=features.as_dict(),
        missing_features=features.missing_features,
    )
