"""Deterministic outcome simulation (spec section 10.5).

Offline/synthetic only: causal uplift cannot be proven without a live
controlled rollout. A case's natural/uplift draws are fixed per case_id, so
every policy is evaluated against the exact same underlying "what would have
happened" randomness -- only whether a policy chose to contact differs.
"""
from dataclasses import dataclass

from app.evaluation.dataset import SyntheticCase
from app.evaluation.policies import PolicyDecision
from app.services.expected_value import action_cost_paise
from app.domain.enums import ActionType

_CONTACT_COST_PAISE = action_cost_paise(ActionType.SEND_EMAIL_RECOVERY) + action_cost_paise(
    ActionType.CREATE_PAYMENT_LINK
)

# Real support/complaint cost of contacting someone who already paid, opted
# out, or is disputing -- not just a moral abstraction (mirrors the
# expected_customer_harm / expected_operational_cost terms in spec 10.2).
_HARM_COST_PER_VIOLATION_PAISE = 5000


@dataclass
class CaseOutcome:
    recovered: bool
    recovered_amount: int
    action_cost: int


def ground_truth_recoverable(case: SyntheticCase) -> bool:
    """Fixed per-case label: would this case recover given ideal
    intervention? Used only to score the recoverability model itself, never
    to decide a policy's actual contact choice."""
    natural = case.natural_draw < case.natural_recovery_prob
    return natural or (case.uplift_draw < case.uplift_prob)


def simulate_outcome(case: SyntheticCase, decision: PolicyDecision) -> CaseOutcome:
    natural_recovered = case.natural_draw < case.natural_recovery_prob

    if case.already_paid or natural_recovered:
        recovered = True
    elif decision.contacted:
        recovered = case.uplift_draw < case.uplift_prob
    else:
        recovered = False

    action_cost = _CONTACT_COST_PAISE if decision.contacted else 0
    action_cost += len(decision.safety_violations) * _HARM_COST_PER_VIOLATION_PAISE

    return CaseOutcome(
        recovered=recovered, recovered_amount=case.amount if recovered else 0, action_cost=action_cost
    )
