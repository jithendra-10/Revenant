"""Pipeline A orchestration (spec section 9): payment failed -> ... -> RECOVERED.

Flow: create case -> enrich (already-paid short-circuit) -> score -> classify
-> propose action -> Safety Gate -> execute (or approval/escalation).
"""
import logging

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import RecoveryCase
from app.db.repositories import create_case, find_case_for_payment, record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, CaseStatus, PipelineType
from app.ml.features import build_pipeline_a_features
from app.ml.pipeline_a_model import score as score_recoverability
from app.pipelines import base as pipeline_base
from app.providers.base import PaymentEvent, PaymentLink
from app.providers.registry import get_provider
from app.services import payment_links
from app.services import root_cause as root_cause_service
from app.services import safety_gate
from app.services import voice as voice_service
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
        return existing

    provider = get_provider(event.provider)
    if provider.is_subscription_charge(event.payment_id):
        return None  # the subscription event opens the case

    customer_email = event.customer_email
    if not customer_email and event.order_id:
        order = provider.fetch_order(event.order_id)
        customer_email = order.customer_email if order else None

    case = create_case(
        db,
        pipeline=PipelineType.PAYMENT_FAILURE.value,
        status=CaseStatus.DETECTED.value,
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

    run_diagnosis(db, case)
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

    features = build_pipeline_a_features(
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

    root_cause_result = root_cause_service.classify(
        failure_code=case.failure_code, failure_reason=case.failure_reason, failure_step=case.failure_step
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

    pipeline_base.generate_receipt_best_effort(db, case)
    execute_case(db, case)
    return case


def execute_case(db: Session, case: RecoveryCase, *, actor: str = "system") -> dict:
    """Run the Safety Gate and, if allowed, execute the recommended action."""
    settings = get_settings()
    provider = get_provider(case.provider)

    if not case.recommended_action:
        return {"status": "no_action_proposed"}
    action = ActionType(case.recommended_action)

    def _run() -> dict:
        already_approved = case.status == CaseStatus.ACTION_APPROVED.value
        result = safety_gate.evaluate(
            case, action, provider=provider, settings=settings, already_approved=already_approved
        )

        if not result.allowed:
            return pipeline_base.handle_gate_block(db, case, result)

        record_audit(
            db, case_id=case.id, event_type=AuditEventType.SAFETY_GATE_PASSED, metadata={"checks": result.checks}
        )
        return _dispatch_action(db, case, action, provider=provider, settings=settings, actor=actor)

    return pipeline_base.with_execution_lock(case.id, _run)


def _gated_generate_voice(
    db: Session, case: RecoveryCase, *, link: PaymentLink, provider, settings
) -> dict | None:
    gate_result = safety_gate.evaluate(
        case,
        ActionType.GENERATE_VOICE_MESSAGE,
        provider=provider,
        settings=settings,
        already_approved=case.status == CaseStatus.ACTION_APPROVED.value,
    )
    if not gate_result.allowed:
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.SAFETY_GATE_BLOCKED,
            metadata={"action": "GENERATE_VOICE_MESSAGE", "block_reason": gate_result.block_reason.value},
        )
        return None
    result = voice_service.generate_voice_message(
        db, case, link_url=link.url, expiry_hours=payment_links.hours_left(link)
    )
    record_audit(db, case_id=case.id, event_type=AuditEventType.VOICE_GENERATED, metadata={"status": result["status"]})
    return result


def _dispatch_action(
    db: Session, case: RecoveryCase, action: ActionType, *, provider, settings, actor: str
) -> dict:
    case.attempt_count += 1

    if action == ActionType.CREATE_PAYMENT_LINK:
        link = payment_links.create_recovery_link(db, case, provider=provider, settings=settings)
        email_result = pipeline_base.gated_send_email(
            db, case, link=link, provider=provider, settings=settings
        )
        voice_result = None
        if case.customer_phone and case.currency == "INR":  # the script is in Hinglish
            try:
                voice_result = _gated_generate_voice(
                    db, case, link=link, provider=provider, settings=settings
                )
            except Exception:  # noqa: BLE001 - voice is best-effort, never blocks the case
                logger.exception("Voice generation failed for case %s; continuing", case.id)

        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.ACTION_EXECUTED,
            actor=actor,
            metadata={"action": action.value, "link_id": link.id},
        )
        transition_case(db, case, CaseStatus.ACTION_EXECUTED, actor=actor)
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        db.flush()
        return {
            "status": "executed",
            "action": action.value,
            "payment_link": {"id": link.id, "url": link.url},
            "email": email_result,
            "voice": voice_result,
        }

    if action == ActionType.WAIT_AND_RECHECK:
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.ACTION_EXECUTED, actor=actor, metadata={"action": action.value}
        )
        transition_case(db, case, CaseStatus.ACTION_EXECUTED, actor=actor)
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        db.flush()
        return {"status": "executed", "action": action.value}

    if action == ActionType.SUGGEST_ALTERNATE_METHOD:
        email_result = None
        if case.customer_email:
            email_result = pipeline_base.gated_send_email(db, case, link=None, provider=provider, settings=settings)
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.ACTION_EXECUTED, actor=actor, metadata={"action": action.value}
        )
        transition_case(db, case, CaseStatus.ACTION_EXECUTED, actor=actor)
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        db.flush()
        return {"status": "executed", "action": action.value, "email": email_result}

    if action == ActionType.ROUTE_TO_SUPPORT:
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.ACTION_EXECUTED, actor=actor, metadata={"action": action.value}
        )
        transition_case(db, case, CaseStatus.ESCALATED, actor=actor, metadata={"reason": "routed_to_support"})
        db.flush()
        return {"status": "escalated", "action": action.value}

    return {"status": "unhandled_action", "action": action.value}
