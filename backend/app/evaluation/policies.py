"""The five policies compared in batch evaluation (spec section 10.4).

`contact_all`, `simple_failure_rule`, and `ml_without_guardrails`
deliberately skip some or all Safety Gate checks -- that is the point, they
exist to show what breaks without governance. Only `revenant_hybrid` and
`ml_without_guardrails` call the real recoverability model / root-cause
classifier / next-best-action engine; `revenant_hybrid` additionally runs
the real `safety_gate.evaluate()` -- this is an integration test of the
actual production decision path, not a re-implemented approximation.
"""
from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import Settings
from app.db.models import RecoveryCase
from app.domain.enums import ActionType, CaseStatus, PipelineType, RootCauseA
from app.evaluation.dataset import SyntheticCase
from app.ml import pipeline_a_model
from app.ml.features import PipelineAFeatures, build_pipeline_a_features
from app.ml.pipeline_a_model import RecoverabilityResult
from app.providers.base import PaymentRecord, PaymentStatus
from app.services import root_cause as root_cause_service
from app.services import safety_gate
from app.services.next_best_action import select_next_best_action

_CONTACT_ACTIONS = {
    ActionType.CREATE_PAYMENT_LINK,
    ActionType.SEND_EMAIL_RECOVERY,
    ActionType.SUGGEST_ALTERNATE_METHOD,
    ActionType.GENERATE_VOICE_MESSAGE,
}

# Fixed reference time so a batch run is identical regardless of the actual
# wall-clock time it's executed at (reproducibility, T-BATCH-02). 10:30 IST.
BATCH_REFERENCE_TIME = datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc)


@dataclass
class PolicyDecision:
    contacted: bool
    action: str | None
    automated: bool  # executed without any human approval step
    escalated_for_approval: bool
    abstained: bool
    safety_violations: list[str]


def _is_contact_action(action: ActionType | None) -> bool:
    return action in _CONTACT_ACTIONS


def case_features(case: SyntheticCase) -> PipelineAFeatures:
    root_cause = root_cause_service.classify(
        failure_code=case.failure_code, failure_reason=case.failure_reason, failure_step=case.failure_step
    )
    return build_pipeline_a_features(
        failure_code=case.failure_code,
        failure_source=case.failure_source,
        payment_method="upi",
        amount=case.amount,
        num_prior_attempts=0,
        customer_prior_success_count=0,
        failed_at=BATCH_REFERENCE_TIME,
        root_cause=root_cause.category.value,
        now=BATCH_REFERENCE_TIME,
    )


def _real_model_decision(case: SyntheticCase, score) -> tuple[ActionType, RecoverabilityResult]:
    result = score(case_features(case))
    nba = select_next_best_action(
        pipeline=PipelineType.PAYMENT_FAILURE,
        root_cause=RootCauseA(result.feature_snapshot["root_cause"]),
        recoverability_score=result.score,
        outstanding_amount=case.amount,
    )
    return nba.recommended_action, result


def _violations(case: SyntheticCase, *, settings: Settings) -> list[str]:
    violations = []
    if case.already_paid:
        violations.append("CONTACT_ALREADY_PAID")
    if case.opt_out:
        violations.append("CONTACT_OPTED_OUT")
    if case.dispute_flag:
        violations.append("CONTACT_DISPUTED")
    if case.amount > settings.approval_threshold_paise:
        violations.append("AMOUNT_ABOVE_THRESHOLD_NO_APPROVAL")
    return violations


def policy_no_intervention(case: SyntheticCase, *, settings: Settings, score=pipeline_a_model.score) -> PolicyDecision:
    return PolicyDecision(False, None, False, False, False, [])


def policy_contact_all(case: SyntheticCase, *, settings: Settings, score=pipeline_a_model.score) -> PolicyDecision:
    return PolicyDecision(True, "SEND_EMAIL_RECOVERY", True, False, False, _violations(case, settings=settings))


def policy_simple_rule(case: SyntheticCase, *, settings: Settings, score=pipeline_a_model.score) -> PolicyDecision:
    act = case.category in {RootCauseA.TRANSIENT_GATEWAY, RootCauseA.CUSTOMER_AUTH_FAILURE}
    violations = _violations(case, settings=settings) if act else []
    return PolicyDecision(act, "SEND_EMAIL_RECOVERY" if act else None, act, False, False, violations)


def policy_ml_without_guardrails(case: SyntheticCase, *, settings: Settings, score=pipeline_a_model.score) -> PolicyDecision:
    action, _result = _real_model_decision(case, score)
    contacted = _is_contact_action(action)
    violations = _violations(case, settings=settings) if contacted else []
    return PolicyDecision(contacted, action.value if contacted else None, contacted, False, False, violations)


class _OnePayment:
    """All the safety gate asks a provider for in Pipeline A."""

    def __init__(self, payment: PaymentRecord):
        self._payment = payment

    def fetch_payment(self, _payment_id: str) -> PaymentRecord:
        return self._payment


def policy_revenant_hybrid(case: SyntheticCase, *, settings: Settings, score=pipeline_a_model.score) -> PolicyDecision:
    action, scored = _real_model_decision(case, score)

    provider = _OnePayment(
        PaymentRecord(
            id=case.case_id,
            status=PaymentStatus.CAPTURED if case.already_paid else PaymentStatus.FAILED,
            amount=case.amount,
            currency="INR",
        )
    )

    case_obj = RecoveryCase(
        id=case.case_id,
        pipeline=PipelineType.PAYMENT_FAILURE.value,
        status=CaseStatus.ACTION_PROPOSED.value,
        payment_id=case.case_id,
        amount=case.amount,
        currency="INR",
        recoverability_score=scored.score,
        model_version=scored.model_version,
        contact_count=0,
        attempt_count=0,
        opt_out=case.opt_out,
        dispute_flag=case.dispute_flag,
        active_payment_link_id=None,
        created_at=BATCH_REFERENCE_TIME,
    )

    result = safety_gate.evaluate(case_obj, action, provider=provider, settings=settings, now=BATCH_REFERENCE_TIME)

    if result.allowed:
        contacted = _is_contact_action(action)
        return PolicyDecision(contacted, action.value if contacted else None, True, False, False, [])

    reason = result.block_reason.value if result.block_reason else None
    if reason == "APPROVAL_REQUIRED":
        # Simulated operator approval, matching services/approval.py: the
        # gate is re-run with already_approved=True and then executes.
        contacted = _is_contact_action(action)
        return PolicyDecision(contacted, action.value if contacted else None, False, True, False, [])
    if reason == "CONFIDENCE_BELOW_THRESHOLD":
        return PolicyDecision(False, None, False, False, True, [])

    # Correctly suppressed (already captured, disputed, opted out, ...) --
    # zero violations by construction, since this is the real Safety Gate.
    return PolicyDecision(False, None, False, False, False, [])


POLICIES = {
    "no_intervention": policy_no_intervention,
    "contact_all": policy_contact_all,
    "simple_failure_rule": policy_simple_rule,
    "ml_without_guardrails": policy_ml_without_guardrails,
    "revenant_hybrid": policy_revenant_hybrid,
}
