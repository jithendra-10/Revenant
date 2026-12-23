"""Pipeline B orchestration (spec sections 7.3, 10): checkout abandonment.

Providers do not reliably announce an order that is never paid, so detection is
scan-based: track orders locally (TrackedOrder), then periodically check
which ones are still unpaid past the abandonment window.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import RecoveryCase, TrackedOrder
from app.db.repositories import create_case, list_scannable_orders, record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, CaseStatus, PipelineType
from app.ml import pipeline_b_model
from app.ml.features import build_pipeline_b_features
from app.pipelines import base as pipeline_base
from app.pipelines import payment_failure
from app.providers.base import EventKind, PaymentEvent
from app.providers.registry import get_provider
from app.services import expected_value, payment_links, safety_gate
from app.services.enrichment import enrich_checkout_abandonment

logger = logging.getLogger(__name__)


def run_scan_and_expire(
    db: Session,
    *,
    min_age_minutes: int = 30,
    max_age_minutes: int = 90,
    expire_after_hours: float = 2.0,
) -> dict:
    created = scan_abandoned_orders(db, min_age_minutes=min_age_minutes, max_age_minutes=max_age_minutes)
    expired = expire_stale_cases(db, max_pending_hours=expire_after_hours)
    return {"cases_created": created, "cases_expired": expired}


def scan_abandoned_orders(db: Session, *, min_age_minutes: int = 30, max_age_minutes: int = 90) -> list[str]:
    """Scheduled scan (spec 7.3): find PENDING tracked orders inside the
    abandonment window and either suppress, hand off to Pipeline A, or open
    a CHECKOUT_ABANDONMENT case.
    """
    now = datetime.now(timezone.utc)
    newer_than = now - timedelta(minutes=max_age_minutes)
    older_than = now - timedelta(minutes=min_age_minutes)

    created_case_ids: list[str] = []

    for tracked in list_scannable_orders(db, older_than=older_than, newer_than=newer_than):
        context = enrich_checkout_abandonment(get_provider(tracked.provider), order_id=tracked.order_id)

        if context.already_paid:
            tracked.scan_status = "SKIPPED_PAID"
            db.flush()
            continue

        if context.failed_payment is not None:
            tracked.scan_status = "HANDED_OFF_TO_A"
            payment = context.failed_payment
            # Returns the existing case if the webhook already created one.
            handed_off_case = payment_failure.handle_payment_failed(
                db,
                PaymentEvent(
                    provider=tracked.provider,
                    event_id=f"scan_{tracked.id}",
                    event_type="abandonment_scan",
                    kind=EventKind.PAYMENT_FAILED,
                    payment_id=payment.id,
                    order_id=tracked.order_id,
                    amount=payment.amount,
                    currency=payment.currency,
                    payment_method=payment.method,
                    failure=payment.failure,
                    customer_email=payment.customer_email or tracked.customer_email,
                    customer_phone=payment.customer_phone or tracked.customer_phone,
                ),
            )
            if handed_off_case:
                tracked.case_id = handed_off_case.id
            db.flush()
            continue

        case = _create_case_and_diagnose(db, tracked)
        tracked.scan_status = "CASE_CREATED"
        tracked.case_id = case.id
        db.flush()
        created_case_ids.append(case.id)

    return created_case_ids


def _create_case_and_diagnose(db: Session, tracked: TrackedOrder) -> RecoveryCase:
    case = create_case(
        db,
        pipeline=PipelineType.CHECKOUT_ABANDONMENT.value,
        status=CaseStatus.DETECTED.value,
        provider=tracked.provider,
        order_id=tracked.order_id,
        amount=tracked.amount,
        currency=tracked.currency,
        customer_email=tracked.customer_email,
        customer_phone=tracked.customer_phone,
    )
    run_diagnosis(db, case)
    return case


def run_diagnosis(db: Session, case: RecoveryCase) -> RecoveryCase:
    """DETECTED -> ENRICHED -> DIAGNOSED -> ACTION_PROPOSED."""
    transition_case(db, case, CaseStatus.ENRICHED)

    features = build_pipeline_b_features(
        order_created_at=case.created_at,
        amount=case.amount,
        currency=case.currency,
        has_customer_email=bool(case.customer_email),
    )
    result = pipeline_b_model.score(features)
    case.recoverability_score = result.score
    case.confidence = result.score
    case.model_version = result.model_version
    case.failure_category = "CHECKOUT_ABANDONED"

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.MODEL_SCORED,
        metadata={
            "score": result.score,
            "model_version": result.model_version,
            "missing_features": result.missing_features,
        },
    )

    transition_case(db, case, CaseStatus.DIAGNOSED)

    # Pipeline B always proposes the same bundle (link + email); there's no
    # root-cause branching like Pipeline A, so we go straight to EV scoring.
    valuation = expected_value.evaluate_action(
        ActionType.CREATE_PAYMENT_LINK,
        recoverability_score=result.score,
        outstanding_amount=case.amount,
        currency=case.currency,
    )
    case.recommended_action = ActionType.CREATE_PAYMENT_LINK.value
    case.expected_net_value = valuation.expected_net_value
    case.alternatives_considered = []

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.ACTION_PROPOSED,
        metadata={"action": case.recommended_action, "expected_net_value": valuation.expected_net_value},
    )
    transition_case(db, case, CaseStatus.ACTION_PROPOSED)
    db.flush()

    pipeline_base.generate_receipt_best_effort(db, case)
    execute_case(db, case)
    return case


def execute_case(db: Session, case: RecoveryCase, *, actor: str = "system") -> dict:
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

        case.attempt_count += 1
        link = payment_links.create_recovery_link(db, case, provider=provider, settings=settings)
        email_result = pipeline_base.gated_send_email(
            db, case, link=link, provider=provider, settings=settings
        )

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
        return {"status": "executed", "action": action.value, "payment_link": {"id": link.id, "url": link.url}, "email": email_result}

    return pipeline_base.with_execution_lock(case.id, _run)


def expire_stale_cases(db: Session, *, max_pending_hours: float = 2.0) -> list[str]:
    """Cases still PAYMENT_PENDING past the monitoring window become
    ABANDONED_UNRECOVERED (spec 7.3: poll every 10 min for up to 2 hours)."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_pending_hours)
    stmt = select(RecoveryCase).where(
        RecoveryCase.pipeline == PipelineType.CHECKOUT_ABANDONMENT.value,
        RecoveryCase.status == CaseStatus.PAYMENT_PENDING.value,
    )

    expired_ids: list[str] = []
    for case in db.scalars(stmt):
        updated_at = case.updated_at if case.updated_at.tzinfo else case.updated_at.replace(tzinfo=timezone.utc)
        if updated_at < cutoff:
            transition_case(db, case, CaseStatus.ABANDONED_UNRECOVERED, metadata={"reason": "no_payment_within_window"})
            db.flush()
            expired_ids.append(case.id)
    return expired_ids
