"""Pipeline C orchestration (spec sections 10, 21 backend): mandate/
subscription failure -> ... -> MANDATE_RECOVERED.

Trigger is a failed subscription charge. Unlike Pipeline A, root cause can
make a case entirely ineligible for automation (a paused/cancelled
subscription), not just low-confidence.
"""
import logging

from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import find_open_mandate_case, record_audit, transition_case
from app.domain.enums import AuditEventType, CaseStatus, PipelineType
from app.ml import pipeline_c_model
from app.ml.features import build_pipeline_c_features
from app.pipelines import base as pipeline_base
from app.providers.base import PaymentEvent, SubscriptionStatus
from app.providers.registry import get_provider
from app.services import root_cause as root_cause_service
from app.services.enrichment import enrich_mandate_failure
from app.services.next_best_action import select_next_best_action

logger = logging.getLogger(__name__)


def handle_subscription_charge_failed(db: Session, event: PaymentEvent) -> RecoveryCase | None:
    if not event.subscription_id or not event.amount or not event.currency:
        logger.warning("%s event %s has no subscription or amount; no case opened", event.provider, event.event_id)
        return None

    # Providers send this again for every failed retry of the same charge.
    existing = find_open_mandate_case(db, event)
    if existing:
        return existing

    failure = event.failure
    if not failure.code:
        # Stripe gives the reason only on the payment behind the invoice.
        subscription = get_provider(event.provider).fetch_subscription(event.subscription_id)
        failure = subscription.failure if subscription else failure

    case = pipeline_base.open_case(
        db,
        dedupe_key=f"{event.provider}:subscription:{event.subscription_id}",  # freed when the case closes
        invoice_id=event.invoice_id,
        pipeline=PipelineType.MANDATE_FAILURE.value,
        provider=event.provider,
        subscription_id=event.subscription_id,
        amount=event.amount,
        currency=event.currency,
        customer_email=event.customer_email,
        customer_phone=event.customer_phone,
        payment_method=event.payment_method,
        failure_code=failure.code,
        failure_reason=failure.reason,
    )

    run_diagnosis(db, case)
    return case


def run_diagnosis(db: Session, case: RecoveryCase) -> RecoveryCase:
    """DETECTED -> ENRICHED -> DIAGNOSED -> ACTION_PROPOSED (or SUPPRESSED)."""
    provider = get_provider(case.provider)

    context = enrich_mandate_failure(provider, subscription_id=case.subscription_id)
    transition_case(
        db,
        case,
        CaseStatus.ENRICHED,
        metadata={"already_recovered": context.already_recovered, "ineligible": context.ineligible},
    )

    if context.already_recovered or context.ineligible:
        reason = "already_recovered" if context.already_recovered else "subscription_ineligible"
        transition_case(db, case, CaseStatus.SUPPRESSED, metadata={"reason": reason})
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.CASE_SUPPRESSED, metadata={"reason": reason.upper()}
        )
        db.flush()
        return case

    subscription = context.subscription
    if subscription and subscription.method and not case.payment_method:
        case.payment_method = subscription.method
    features = build_pipeline_c_features(
        failure_reason=case.failure_reason,
        payment_method=case.payment_method,
        amount=case.amount,
        currency=case.currency,
    )
    recoverability = pipeline_c_model.score(features)
    case.recoverability_score = recoverability.score
    case.confidence = recoverability.score
    case.model_version = recoverability.model_version

    root_cause_result = root_cause_service.classify_mandate_failure(
        failure_reason=case.failure_reason, subscription_status=subscription.status.value if subscription else None
    )
    case.failure_category = root_cause_result.category.value

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.MODEL_SCORED,
        metadata={
            "score": recoverability.score,
            "model_version": recoverability.model_version,
            "missing_features": recoverability.missing_features,
        },
    )
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.ROOT_CAUSE_CLASSIFIED,
        metadata={"category": root_cause_result.category.value, "confidence": root_cause_result.confidence},
    )

    transition_case(db, case, CaseStatus.DIAGNOSED)

    nba = select_next_best_action(
        pipeline=PipelineType.MANDATE_FAILURE,
        root_cause=root_cause_result.category,
        recoverability_score=recoverability.score,
        outstanding_amount=case.amount,
        currency=case.currency,
        can_retry=not subscription or subscription.status != SubscriptionStatus.HALTED,
    )
    case.recommended_action = nba.recommended_action.value
    case.expected_net_value = nba.expected_net_value
    case.alternatives_considered = [a.to_json() for a in nba.alternatives]

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.ACTION_PROPOSED,
        metadata={"action": nba.recommended_action.value, "expected_net_value": nba.expected_net_value},
    )
    transition_case(db, case, CaseStatus.ACTION_PROPOSED)
    db.flush()

    pipeline_base.execute_with_receipt(db, case)
    return case
