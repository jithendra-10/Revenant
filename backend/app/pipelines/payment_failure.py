"""Pipeline A orchestration (spec section 9): payment failed -> ... -> RECOVERED.

Flow: create case -> enrich (already-paid short-circuit) -> score -> classify
-> propose action -> Safety Gate -> execute (or approval/escalation).
"""
import logging

from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import (
    find_case_for_payment,
    order_key,
    payment_key,
    record_audit,
    transition_case,
)
from app.domain.enums import AuditEventType, CaseStatus, PipelineType
from app.ml.features import build_pipeline_a_features
from app.ml.pipeline_a_model import score as score_recoverability
from app.pipelines import base as pipeline_base
from app.providers.base import PaymentEvent
from app.providers.registry import get_provider
from app.services import fraud
from app.services import root_cause as root_cause_service
from app.services.enrichment import enrich_payment_failure
from app.services.next_best_action import select_next_best_action

logger = logging.getLogger(__name__)


def handle_payment_failed(db: Session, event: PaymentEvent) -> RecoveryCase | None:
    if not event.payment_id or not event.amount or not event.currency:
        logger.warning("%s event %s has no payment or amount; no case opened", event.provider, event.event_id)
        return None

    # A second failed try on the same payment, order or recovery link belongs
    # to the case that is already there. It must not start more messages.
    existing = find_case_for_payment(db, event)
    if existing:
        fraud.record_attempt(db, event, existing)
        fraud.recheck_related_cases(db, existing)
        return existing

    provider = get_provider(event.provider)
    if provider.is_subscription_charge(event.payment_id):
        return None  # the subscription event opens the case

    customer_email = event.customer_email
    if not customer_email and event.order_id:
        order = provider.fetch_order(event.order_id)
        customer_email = order.customer_email if order else None

    case = pipeline_base.open_case(
        db,
        dedupe_key=(
            order_key(event.provider, event.order_id)
            if event.order_id
            else payment_key(event.provider, event.payment_id)
        ),
        pipeline=PipelineType.PAYMENT_FAILURE.value,
        provider=event.provider,
        payment_id=event.payment_id,
        order_id=event.order_id,
        amount=event.amount,
        currency=event.currency,
        customer_email=customer_email,
        customer_phone=event.customer_phone,
        payment_method=event.payment_method,
        failure_code=event.failure.code,
        failure_source=event.failure.source,
        failure_step=event.failure.step,
        failure_reason=event.failure.reason,
    )

    fraud.record_attempt(db, event, case)
    run_diagnosis(db, case)
    fraud.recheck_related_cases(db, case)
    return case


def run_diagnosis(db: Session, case: RecoveryCase) -> RecoveryCase:
    """DETECTED -> ENRICHED -> DIAGNOSED -> ACTION_PROPOSED (or SUPPRESSED)."""
    provider = get_provider(case.provider)

    context = enrich_payment_failure(provider, payment_id=case.payment_id, order_id=case.order_id)
    transition_case(db, case, CaseStatus.ENRICHED, metadata={"already_paid": context.already_paid})

    if context.already_paid:
        transition_case(db, case, CaseStatus.SUPPRESSED, metadata={"reason": "already_paid"})
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.CASE_SUPPRESSED,
            metadata={"reason": "PAYMENT_ALREADY_CAPTURED"},
        )
        db.flush()
        return case

    root_cause_result = root_cause_service.classify(
        failure_code=case.failure_code, failure_reason=case.failure_reason, failure_step=case.failure_step
    )
    features = build_pipeline_a_features(
        root_cause=root_cause_result.category.value,
        failure_code=case.failure_code,
        failure_source=case.failure_source,
        payment_method=case.payment_method,
        amount=case.amount,
        currency=case.currency,
        num_prior_attempts=context.prior_attempts,
        customer_prior_success_count=context.customer_prior_success_count,
        failed_at=case.created_at,
    )
    recoverability = score_recoverability(features)
    case.recoverability_score = recoverability.score
    case.confidence = recoverability.score
    case.model_version = recoverability.model_version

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
        pipeline=PipelineType.PAYMENT_FAILURE,
        root_cause=root_cause_result.category,
        recoverability_score=recoverability.score,
        outstanding_amount=case.amount,
        currency=case.currency,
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
