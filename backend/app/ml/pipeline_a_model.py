"""Pipeline A recoverability model (spec 12.1).

P0 baseline: a hand-calibrated logistic regression (documented coefficients,
no training loop yet) run through a sigmoid. Swapping in a trained
XGBoost/calibrated model later only requires replacing `score()` -- the
feature contract (PipelineAFeatures) and output shape stay the same, so
callers never need to change.
"""
import math
from dataclasses import dataclass

from app.ml.features import PipelineAFeatures

MODEL_VERSION = "pipeline_a_logistic_v1"

# Hand-calibrated weights. Positive weight increases recoverability.
_INTERCEPT = 0.10
_FAILURE_SOURCE_WEIGHTS = {
    "gateway": 0.55,
    "bank": 0.05,
    "customer": -0.10,
    "business": -0.30,
}
_AMOUNT_BAND_WEIGHTS = {"low": 0.15, "medium": 0.0, "high": -0.25}
_PRIOR_ATTEMPT_WEIGHT = -0.20
_PRIOR_SUCCESS_WEIGHT = 0.08
_TIME_DECAY_WEIGHT = -0.0015  # per minute elapsed since failure


@dataclass
class RecoverabilityResult:
    score: float
    model_version: str
    feature_snapshot: dict
    missing_features: list[str]


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


def score(features: PipelineAFeatures) -> RecoverabilityResult:
    z = _INTERCEPT
    z += _FAILURE_SOURCE_WEIGHTS.get(features.failure_source or "", -0.05)
    z += _AMOUNT_BAND_WEIGHTS.get(features.amount_band, 0.0)
    z += _PRIOR_ATTEMPT_WEIGHT * min(features.num_prior_attempts, 5)
    z += _PRIOR_SUCCESS_WEIGHT * min(features.customer_prior_success_count, 5)
    z += _TIME_DECAY_WEIGHT * min(features.time_since_failure_minutes, 600)

    probability = _sigmoid(z)
    # Missing critical evidence caps confidence rather than crashing (T-ML-03).
    if features.missing_features:
        probability = min(probability, 0.55)

    return RecoverabilityResult(
        score=round(probability, 4),
        model_version=MODEL_VERSION,
        feature_snapshot=features.as_dict(),
        missing_features=features.missing_features,
    )
