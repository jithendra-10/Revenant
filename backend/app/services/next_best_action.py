"""Next-best-action engine (spec section 14).

Selects from an allowlist only, filtered first by pipeline/root-cause
eligibility, then ranked by expected net value. This module never decides
whether an action is *safe* to run -- that is the Safety Gate's job.
"""
from dataclasses import dataclass

from app.domain.enums import ActionType, PipelineType, RootCauseA, RootCauseC
from app.services.expected_value import ActionValuation, rank_actions

# Which candidate actions are even considered for a given root cause. This is
# domain policy, not a model: a duplicate-attempt case should never be
# auto-linked, for example.
_ROOT_CAUSE_CANDIDATES: dict[RootCauseA, list[ActionType]] = {
    RootCauseA.TRANSIENT_GATEWAY: [
        ActionType.WAIT_AND_RECHECK,
        ActionType.CREATE_PAYMENT_LINK,
    ],
    RootCauseA.CUSTOMER_AUTH_FAILURE: [
        ActionType.CREATE_PAYMENT_LINK,
        ActionType.WAIT_AND_RECHECK,
    ],
    RootCauseA.INSUFFICIENT_FUNDS: [
        ActionType.SUGGEST_ALTERNATE_METHOD,
        ActionType.WAIT_AND_RECHECK,
    ],
    RootCauseA.INVALID_INSTRUMENT: [
        ActionType.SUGGEST_ALTERNATE_METHOD,
        ActionType.CREATE_PAYMENT_LINK,
    ],
    RootCauseA.DUPLICATE_ATTEMPT: [ActionType.ROUTE_TO_SUPPORT],
    RootCauseA.POLICY_INELIGIBLE: [ActionType.ROUTE_TO_SUPPORT],
    RootCauseA.UNKNOWN: [ActionType.ROUTE_TO_SUPPORT],
}

# Pipeline C: never retry a card that's simply dead (EXPIRED_CARD_MANDATE) --
# only offer a fresh Payment Link so the customer can supply a new
# instrument. SUBSCRIPTION_PAUSED is administrative, not automatable.
_MANDATE_ROOT_CAUSE_CANDIDATES: dict[RootCauseC, list[ActionType]] = {
    RootCauseC.TRANSIENT_BANK_FAILURE: [
        ActionType.RETRY_MANDATE,
        ActionType.CREATE_PAYMENT_LINK,
    ],
    RootCauseC.EXPIRED_CARD_MANDATE: [ActionType.CREATE_PAYMENT_LINK],
    RootCauseC.LIMIT_EXCEEDED: [
        ActionType.RETRY_MANDATE,
        ActionType.CREATE_PAYMENT_LINK,
    ],
    RootCauseC.SUBSCRIPTION_PAUSED: [ActionType.ROUTE_TO_SUPPORT],
    RootCauseC.UNKNOWN: [ActionType.ROUTE_TO_SUPPORT],
}


@dataclass
class NextBestActionResult:
    recommended_action: ActionType
    expected_net_value: float
    alternatives: list[ActionValuation]


def select_next_best_action(
    *,
    pipeline: PipelineType,
    root_cause: RootCauseA | RootCauseC,
    recoverability_score: float,
    outstanding_amount: int,
    currency: str = "INR",
    can_retry: bool = True,
) -> NextBestActionResult:
    """`can_retry` is False once the provider has given up on a subscription."""
    if pipeline == PipelineType.MANDATE_FAILURE:
        candidates = _MANDATE_ROOT_CAUSE_CANDIDATES.get(root_cause, [ActionType.ROUTE_TO_SUPPORT])
    else:
        candidates = _ROOT_CAUSE_CANDIDATES.get(root_cause, [ActionType.ROUTE_TO_SUPPORT])

    if not can_retry:
        candidates = [a for a in candidates if a != ActionType.RETRY_MANDATE]

    ranked = rank_actions(
        candidates,
        recoverability_score=recoverability_score,
        outstanding_amount=outstanding_amount,
        currency=currency,
    )
    top = ranked[0]
    return NextBestActionResult(
        recommended_action=top.action,
        expected_net_value=top.expected_net_value,
        alternatives=ranked[1:],
    )
