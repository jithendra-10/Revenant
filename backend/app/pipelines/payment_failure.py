"""Pipeline A orchestration (spec section 9): payment.failed -> ... -> RECOVERED.

Flow: create case -> enrich (already-paid short-circuit) -> score -> classify
-> propose action -> Safety Gate -> execute (or approval/escalation).
"""
import logging

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import RecoveryCase
from app.db.repositories import create_case, record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, CaseStatus, PipelineType
from app.ml.features import build_pipeline_a_features
from app.ml.pipeline_a_model import score as score_recoverability
from app.pipelines import base as pipeline_base
from app.services import payment_links
from app.services import root_cause as root_cause_service
from app.services import safety_gate
from app.services import voice as voice_service
from app.services.enrichment import enrich_payment_failure
from app.services.next_best_action import select_next_best_action
from app.services.razorpay_gateway import MockRazorpayGateway, get_gateway

logger = logging.getLogger(__name__)


def handle_payment_failed(db: Session, *, entity: dict) -> RecoveryCase | None:
    payment_data = (entity.get("payment") or {}).get("entity") or {}
    payment_id = payment_data.get("id")
    if not payment_id:
        return None

    # In demo mode, seed the mock gateway with the webhook's own data so
    # later authoritative re-fetches (enrichment, Safety Gate) agree with the
    # event that created the case, exactly as a real Razorpay payment record
    # would. If the gateway already knows this payment_id (e.g. it was
    # pre-seeded as already captured to simulate a delayed/duplicate
    # webhook), that existing state is authoritative and must not be
    # overwritten.
    gateway = get_gateway()
    if isinstance(gateway, MockRazorpayGateway) and not gateway.has_payment(payment_id):
        gateway.seed_payment(
            payment_id,
            amount=payment_data.get("amount", 480000),
            currency=payment_data.get("currency", "INR"),
            order_id=payment_data.get("order_id"),
            status="failed",
            method=payment_data.get("method", "upi"),
            error_code=payment_data.get("error_code"),
            error_source=payment_data.get("error_source"),
            error_step=payment_data.get("error_step"),
            error_reason=payment_data.get("error_reason"),
        )

    case = create_case(
        db,
        pipeline=PipelineType.PAYMENT_FAILURE.value,
        status=CaseStatus.DETECTED.value,
        payment_id=payment_id,
        order_id=payment_data.get("order_id"),
        amount=payment_data.get("amount", 0),
        currency=payment_data.get("currency", "INR"),
        customer_email=payment_data.get("email"),
        customer_phone=payment_data.get("contact"),
        payment_method=payment_data.get("method"),
        failure_code=payment_data.get("error_code"),
        failure_source=payment_data.get("error_source"),
        failure_step=payment_data.get("error_step"),
        failure_reason=payment_data.get("error_reason"),
    )

    run_diagnosis(db, case)
    return case


def run_diagnosis(db: Session, case: RecoveryCase) -> RecoveryCase:
    """DETECTED -> ENRICHED -> DIAGNOSED -> ACTION_PROPOSED (or SUPPRESSED)."""
    gateway = get_gateway()

    context = enrich_payment_failure(gateway, payment_id=case.payment_id, order_id=case.order_id)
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
        payment_method=(context.payment or {}).get("method"),
        amount=case.amount,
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
    gateway = get_gateway()

    if not case.recommended_action:
        return {"status": "no_action_proposed"}
    action = ActionType(case.recommended_action)

    def _run() -> dict:
        already_approved = case.status == CaseStatus.ACTION_APPROVED.value
        result = safety_gate.evaluate(
            case, action, gateway=gateway, settings=settings, already_approved=already_approved
        )

        if not result.allowed:
            return pipeline_base.handle_gate_block(db, case, result)

        record_audit(
            db, case_id=case.id, event_type=AuditEventType.SAFETY_GATE_PASSED, metadata={"checks": result.checks}
        )
        return _dispatch_action(db, case, action, gateway=gateway, settings=settings, actor=actor)

    return pipeline_base.with_execution_lock(case.id, _run)


def _gated_generate_voice(
    db: Session, case: RecoveryCase, *, link_url: str, gateway, settings
) -> dict | None:
    gate_result = safety_gate.evaluate(
        case,
        ActionType.GENERATE_VOICE_MESSAGE,
        gateway=gateway,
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
        db, case, link_url=link_url, expiry_hours=settings.default_link_expiry_hours
    )
    record_audit(db, case_id=case.id, event_type=AuditEventType.VOICE_GENERATED, metadata={"status": result["status"]})
    return result


def _dispatch_action(
    db: Session, case: RecoveryCase, action: ActionType, *, gateway, settings, actor: str
) -> dict:
    case.attempt_count += 1

    if action == ActionType.CREATE_PAYMENT_LINK:
        link = payment_links.create_recovery_link(db, case, gateway=gateway, settings=settings)
        email_result = pipeline_base.gated_send_email(
            db, case, link_url=link["short_url"], gateway=gateway, settings=settings
        )
        voice_result = None
        if case.customer_phone:
            try:
                voice_result = _gated_generate_voice(
                    db, case, link_url=link["short_url"], gateway=gateway, settings=settings
                )
            except Exception:  # noqa: BLE001 - voice is best-effort, never blocks the case
                logger.exception("Voice generation failed for case %s; continuing", case.id)

        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.ACTION_EXECUTED,
            actor=actor,
            metadata={"action": action.value, "link_id": link["id"]},
        )
        transition_case(db, case, CaseStatus.ACTION_EXECUTED, actor=actor)
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        db.flush()
        return {
            "status": "executed",
            "action": action.value,
            "payment_link": link,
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
            email_result = pipeline_base.gated_send_email(db, case, link_url=None, gateway=gateway, settings=settings)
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
