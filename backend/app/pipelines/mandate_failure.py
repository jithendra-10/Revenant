"""Pipeline C orchestration (spec sections 10, 21 backend): mandate/
subscription failure -> ... -> MANDATE_RECOVERED.

Trigger is `subscription.charged.failed`. Unlike Pipeline A, root cause can
make a case entirely ineligible for automation (a paused/cancelled
subscription), not just low-confidence.
"""
import logging

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import RecoveryCase
from app.db.repositories import create_case, record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, CaseStatus, PipelineType
from app.ml import pipeline_c_model
from app.ml.features import build_pipeline_c_features
from app.pipelines import base as pipeline_base
from app.services import mandate_retry, payment_links, safety_gate
from app.services import root_cause as root_cause_service
from app.services.enrichment import enrich_mandate_failure
from app.services.next_best_action import select_next_best_action
from app.services.razorpay_gateway import MockRazorpayGateway, get_gateway

logger = logging.getLogger(__name__)


def handle_subscription_charged_failed(db: Session, *, entity: dict) -> RecoveryCase | None:
    subscription_data = (entity.get("subscription") or {}).get("entity") or {}
    payment_data = (entity.get("payment") or {}).get("entity") or {}
    subscription_id = subscription_data.get("id")
    if not subscription_id:
        return None

    # Same seed-consistency guard as Pipelines A/B: only seed if the mock
    # gateway doesn't already know this subscription.
    gateway = get_gateway()
    if isinstance(gateway, MockRazorpayGateway) and not gateway.has_subscription(subscription_id):
        gateway.seed_subscription(
            subscription_id,
            status=subscription_data.get("status", "active"),
            plan_id=subscription_data.get("plan_id", "plan_demo"),
            amount=payment_data.get("amount", 500000),
            currency=payment_data.get("currency", "INR"),
            method=payment_data.get("method", "card"),
            last_charge_status="failed",
        )

    case = create_case(
        db,
        pipeline=PipelineType.MANDATE_FAILURE.value,
        status=CaseStatus.DETECTED.value,
        subscription_id=subscription_id,
        amount=payment_data.get("amount", 0),
        currency=payment_data.get("currency", "INR"),
        customer_email=payment_data.get("email"),
        customer_phone=payment_data.get("contact"),
        payment_method=payment_data.get("method"),
        failure_code=payment_data.get("error_code"),
        failure_reason=payment_data.get("error_reason"),
    )

    run_diagnosis(db, case)
    return case


def run_diagnosis(db: Session, case: RecoveryCase) -> RecoveryCase:
    """DETECTED -> ENRICHED -> DIAGNOSED -> ACTION_PROPOSED (or SUPPRESSED)."""
    gateway = get_gateway()

    context = enrich_mandate_failure(gateway, subscription_id=case.subscription_id)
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

    subscription = context.subscription or {}
    features = build_pipeline_c_features(
        failure_reason=case.failure_reason,
        payment_method=subscription.get("method"),
        amount=case.amount,
    )
    recoverability = pipeline_c_model.score(features)
    case.recoverability_score = recoverability.score
    case.confidence = recoverability.score
    case.model_version = recoverability.model_version

    root_cause_result = root_cause_service.classify_mandate_failure(
        failure_reason=case.failure_reason, subscription_status=subscription.get("status")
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


def _dispatch_action(db: Session, case: RecoveryCase, action: ActionType, *, gateway, settings, actor: str) -> dict:
    case.attempt_count += 1

    if action == ActionType.RETRY_MANDATE:
        retry_result = mandate_retry.retry_mandate(db, case, gateway=gateway)
        email_result = None
        if case.customer_email:
            email_result = pipeline_base.gated_send_email(db, case, link_url=None, gateway=gateway, settings=settings)

        record_audit(
            db, case_id=case.id, event_type=AuditEventType.ACTION_EXECUTED, actor=actor, metadata={"action": action.value}
        )
        transition_case(db, case, CaseStatus.ACTION_EXECUTED, actor=actor)
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        db.flush()
        return {"status": "executed", "action": action.value, "retry": retry_result, "email": email_result}

    if action == ActionType.CREATE_PAYMENT_LINK:
        link = payment_links.create_recovery_link(db, case, gateway=gateway, settings=settings)
        email_result = pipeline_base.gated_send_email(
            db, case, link_url=link["short_url"], gateway=gateway, settings=settings
        )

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
        return {"status": "executed", "action": action.value, "payment_link": link, "email": email_result}

    if action == ActionType.ROUTE_TO_SUPPORT:
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.ACTION_EXECUTED, actor=actor, metadata={"action": action.value}
        )
        transition_case(db, case, CaseStatus.ESCALATED, actor=actor, metadata={"reason": "routed_to_support"})
        db.flush()
        return {"status": "escalated", "action": action.value}

    return {"status": "unhandled_action", "action": action.value}
