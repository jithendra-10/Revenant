"""Expected-value calculation for candidate recovery actions (spec 10.2).

Expected Net Value(a) = P(recovery | action) * outstanding_amount
                        - action_cost(a) - incentive_cost(a)
                        - expected_customer_harm(a) - expected_operational_cost(a)

All costs/harms are configured constants for the MVP (not learned), and are
clearly a business-assumption input, not a measured quantity.
"""
from dataclasses import dataclass

from app.domain.enums import ActionType
from app.domain.money import from_inr_paise

# (action_cost_paise, harm_fraction_of_amount, operational_cost_paise, recovery_multiplier)
_ACTION_ECONOMICS: dict[ActionType, tuple[int, float, int, float]] = {
    # WAIT_AND_RECHECK is "do nothing and hope it self-resolves" -- it must
    # never out-rank an active, low-cost contact action just because it's
    # free; 0.45 reflects that most failures need customer action to fix,
    # not just time (transient gateway errors are the exception, and even
    # there a payment link still helps rather than hurts).
    ActionType.WAIT_AND_RECHECK: (0, 0.0, 0, 0.45),
    ActionType.CREATE_PAYMENT_LINK: (1000, 0.02, 0, 1.0),
    ActionType.SUGGEST_ALTERNATE_METHOD: (0, 0.01, 0, 0.7),
    ActionType.SEND_EMAIL_RECOVERY: (200, 0.01, 0, 0.9),
    ActionType.GENERATE_VOICE_MESSAGE: (500, 0.03, 0, 0.6),
    ActionType.ROUTE_TO_SUPPORT: (0, 0.0, 2000, 0.5),
    # An active, zero-friction mandate recharge attempt -- no customer
    # contact at all, so unlike CREATE_PAYMENT_LINK it carries no harm/cost
    # drag. For a genuinely transient failure this should generally win over
    # CREATE_PAYMENT_LINK's harm+cost overhead, matching spec UC-4's stated
    # preference for retry-before-link on transient mandate failures.
    ActionType.RETRY_MANDATE: (0, 0.0, 0, 0.97),
}


@dataclass
class ActionValuation:
    action: ActionType
    expected_net_value: float
    recovery_probability: float

    def to_json(self) -> dict:
        """Stored on the case so the UI can show why an alternative lost."""
        return {
            "action": self.action.value,
            "expected_net_value": self.expected_net_value,  # smallest unit of the case currency
            "recovery_probability": self.recovery_probability,
        }


def action_cost_paise(action: ActionType) -> int:
    """Public accessor so other modules (e.g. batch evaluation) don't reach
    into the private economics table directly."""
    return _ACTION_ECONOMICS.get(action, (0, 0.0, 0, 0.5))[0]


def evaluate_action(action: ActionType, *, recoverability_score: float, outstanding_amount: int, currency: str = "INR") -> ActionValuation:
    action_cost, harm_fraction, operational_cost, multiplier = _ACTION_ECONOMICS.get(
        action, (0, 0.0, 0, 0.5)
    )
    recovery_probability = min(recoverability_score * multiplier, 1.0)
    expected_harm = harm_fraction * outstanding_amount
    # Costs are set in paise. With no rate they are left out; such a case needs approval anyway.
    costs = from_inr_paise(action_cost + operational_cost, currency) or 0
    net_value = recovery_probability * outstanding_amount - costs - expected_harm
    return ActionValuation(
        action=action, expected_net_value=round(net_value, 2), recovery_probability=round(recovery_probability, 4)
    )


def rank_actions(
    candidates: list[ActionType], *, recoverability_score: float, outstanding_amount: int, currency: str = "INR"
) -> list[ActionValuation]:
    valuations = [
        evaluate_action(
            a, recoverability_score=recoverability_score, outstanding_amount=outstanding_amount, currency=currency
        )
        for a in candidates
    ]
    return sorted(valuations, key=lambda v: v.expected_net_value, reverse=True)
