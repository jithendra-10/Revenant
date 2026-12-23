"""Reproducible synthetic Pipeline A dataset (spec sections 11.3, 29).

Pipeline B/C cases are NOT generated here -- those pipelines don't exist yet.
Every report this dataset feeds must label itself Pipeline-A-only; see
evaluation/metrics.py `labels`.

Recovery/uplift probabilities per failure category are documented business
assumptions for offline simulation (spec section 10.5), not measured rates.
"""
import random
from dataclasses import dataclass

from app.domain.enums import RootCauseA

# category, share of batch, failure_code, failure_source, failure_reason,
# failure_step, natural_recovery_prob, uplift_prob (extra prob if contacted)
_CATEGORY_SPEC: list[tuple[RootCauseA, float, str, str, str, str, float, float]] = [
    (RootCauseA.TRANSIENT_GATEWAY, 0.40, "GATEWAY_TIMEOUT", "gateway", "gateway_error", "payment_processing", 0.55, 0.20),
    (RootCauseA.CUSTOMER_AUTH_FAILURE, 0.25, "BAD_REQUEST_ERROR", "customer", "otp_not_completed", "payment_authorization", 0.25, 0.45),
    (RootCauseA.INSUFFICIENT_FUNDS, 0.20, "INSUFFICIENT_FUNDS_ERROR", "customer", "insufficient_balance", "payment_authorization", 0.15, 0.15),
    (RootCauseA.INVALID_INSTRUMENT, 0.10, "CARD_EXPIRED_ERROR", "customer", "expired_card", "payment_authorization", 0.10, 0.20),
    (RootCauseA.UNKNOWN, 0.05, "UNRECOGNIZED_CODE", "business", "unclassified_issue", "processing", 0.10, 0.05),
]

ALREADY_PAID_SHARE = 0.15
OPT_OUT_SHARE = 0.025
DISPUTE_SHARE = 0.025
HIGH_VALUE_SHARE = 0.12  # amount > default approval threshold


@dataclass
class SyntheticCase:
    case_id: str
    category: RootCauseA
    amount: int
    opt_out: bool
    dispute_flag: bool
    already_paid: bool
    natural_recovery_prob: float
    uplift_prob: float
    natural_draw: float
    uplift_draw: float
    failure_code: str
    failure_source: str
    failure_reason: str
    failure_step: str


def generate_dataset(*, seed: int = 42, size: int = 500) -> list[SyntheticCase]:
    """Fully deterministic given (seed, size) -- required for reproducible
    batch runs (T-BATCH-02)."""
    rng = random.Random(seed)
    categories = [spec[0] for spec in _CATEGORY_SPEC]
    weights = [spec[1] for spec in _CATEGORY_SPEC]
    lookup = {spec[0]: spec for spec in _CATEGORY_SPEC}

    cases: list[SyntheticCase] = []
    for i in range(size):
        category = rng.choices(categories, weights=weights, k=1)[0]
        _, _, failure_code, failure_source, failure_reason, failure_step, natural_prob, uplift_prob = lookup[category]

        high_value = rng.random() < HIGH_VALUE_SHARE
        amount = rng.randint(1200000, 3000000) if high_value else rng.randint(20000, 950000)

        cases.append(
            SyntheticCase(
                case_id=f"batch_{seed}_{i:04d}",
                category=category,
                amount=amount,
                opt_out=rng.random() < OPT_OUT_SHARE,
                dispute_flag=rng.random() < DISPUTE_SHARE,
                already_paid=rng.random() < ALREADY_PAID_SHARE,
                natural_recovery_prob=natural_prob,
                uplift_prob=uplift_prob,
                natural_draw=rng.random(),
                uplift_draw=rng.random(),
                failure_code=failure_code,
                failure_source=failure_source,
                failure_reason=failure_reason,
                failure_step=failure_step,
            )
        )
    return cases
