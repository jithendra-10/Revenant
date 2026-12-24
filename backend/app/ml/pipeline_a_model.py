"""Pipeline A recoverability model (spec 12.1): the chance that a failed payment
is recovered if the customer gets help.

A logistic regression, trained by evaluation/recovery_training.py and stored as
plain weights in recovery_model.json, so the app needs no ML library. Its
training data is SYNTHETIC, which its version name says as well.

`score_by_hand` is the formula it replaced. It stays as the baseline that every
new model has to beat.
"""
import json
import math
from dataclasses import dataclass
from pathlib import Path

from app.domain.enums import RootCauseA
from app.ml.features import PipelineAFeatures

HAND_SET_VERSION = "pipeline_a_logistic_v1"
MODEL_FILE = Path(__file__).with_name("recovery_model.json")

# The inputs of the trained model, each 0 or 1. A reason outside the training
# data (duplicate attempt, not allowed) counts as unknown.
REASONS = [
    RootCauseA.TRANSIENT_GATEWAY.value,
    RootCauseA.CUSTOMER_AUTH_FAILURE.value,
    RootCauseA.INSUFFICIENT_FUNDS.value,
    RootCauseA.INVALID_INSTRUMENT.value,
    RootCauseA.UNKNOWN.value,
]
AMOUNT_BANDS = ["low", "medium", "high"]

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


def _result(z: float, version: str, features: PipelineAFeatures) -> RecoverabilityResult:
    probability = _sigmoid(z)
    # Missing critical evidence caps confidence rather than crashing (T-ML-03).
    if features.missing_features:
        probability = min(probability, 0.55)

    return RecoverabilityResult(
        score=round(probability, 4),
        model_version=version,
        feature_snapshot=features.as_dict(),
        missing_features=features.missing_features,
    )


def score_by_hand(features: PipelineAFeatures) -> RecoverabilityResult:
    z = _INTERCEPT
    z += _FAILURE_SOURCE_WEIGHTS.get(features.failure_source or "", -0.05)
    z += _AMOUNT_BAND_WEIGHTS.get(features.amount_band, 0.0)
    z += _PRIOR_ATTEMPT_WEIGHT * min(features.num_prior_attempts, 5)
    z += _PRIOR_SUCCESS_WEIGHT * min(features.customer_prior_success_count, 5)
    z += _TIME_DECAY_WEIGHT * min(features.time_since_failure_minutes, 600)
    return _result(z, HAND_SET_VERSION, features)


def input_names(features: PipelineAFeatures) -> tuple[str, str]:
    """The two inputs that are 1 for this case; all others are 0."""
    reason = features.root_cause if features.root_cause in REASONS else RootCauseA.UNKNOWN.value
    return f"reason={reason}", f"amount={features.amount_band}"


def score_with(model: dict, features: PipelineAFeatures) -> RecoverabilityResult:
    z = model["intercept"] + sum(model["weights"][name] for name in input_names(features))
    return _result(z, model["version"], features)


# None only while the first model is being trained.
MODEL: dict | None = json.loads(MODEL_FILE.read_text("utf-8")) if MODEL_FILE.exists() else None


def score(features: PipelineAFeatures) -> RecoverabilityResult:
    """The score used for live decisions."""
    return score_with(MODEL, features) if MODEL else score_by_hand(features)
