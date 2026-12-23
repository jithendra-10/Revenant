"""Shared orchestration helpers used by every pipeline module.

Keeps Safety Gate wiring, execution locking, and best-effort receipt
generation identical across pipelines so approval/escalation semantics never
drift between Pipeline A, B, (and future C).
"""
import logging
from typing import Callable

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import RecoveryCase
from app.db.repositories import record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, CaseStatus
from app.ingestion.idempotency import acquire_lock, release_lock
from app.providers.base import PaymentLink, PaymentProvider
from app.providers.registry import get_provider
from app.services import email as email_service
from app.services import llm_receipt
from app.services import safety_gate

logger = logging.getLogger(__name__)


def with_execution_lock(case_id: str, fn: Callable[[], dict]) -> dict:
    lock_key = f"case_execute:{case_id}"
    if not acquire_lock(lock_key, ttl_seconds=30):
        return {"status": "conflict", "message": "Another execution is already in progress for this case"}
    try:
        return fn()
    finally:
        release_lock(lock_key)


def handle_gate_block(db: Session, case: RecoveryCase, result: safety_gate.SafetyGateResult) -> dict:
    """Audit + transition a case the Safety Gate blocked."""
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.SAFETY_GATE_BLOCKED,
        metadata={
            "block_reason": result.block_reason.value if result.block_reason else None,
            "checks": result.checks,
        },
    )
    if result.requires_human_approval:
        case.approval_required = True
        transition_case(db, case, CaseStatus.APPROVAL_REQUIRED, metadata={"block_reason": result.block_reason.value})
        record_audit(db, case_id=case.id, event_type=AuditEventType.APPROVAL_REQUESTED)
    elif result.block_reason and result.block_reason.value == "CONFIDENCE_BELOW_THRESHOLD":
        transition_case(db, case, CaseStatus.ESCALATED, metadata={"block_reason": result.block_reason.value})
    db.flush()
    return {"status": "blocked", "block_reason": result.block_reason.value if result.block_reason else None}


def gated_send_email(
    db: Session, case: RecoveryCase, *, link: PaymentLink | None, provider: PaymentProvider, settings: Settings
) -> dict | None:
    if not case.customer_email:
        return None  # Stripe and PayPal do not always say who the customer is
    gate_result = safety_gate.evaluate(
        case,
        ActionType.SEND_EMAIL_RECOVERY,
        provider=provider,
        settings=settings,
        # The operator approved the whole recovery, not only the link.
        already_approved=case.status == CaseStatus.ACTION_APPROVED.value,
    )
    if not gate_result.allowed:
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.SAFETY_GATE_BLOCKED,
            metadata={"action": "SEND_EMAIL_RECOVERY", "block_reason": gate_result.block_reason.value},
        )
        return None
    result = email_service.send_recovery_email(db, case, link=link, settings=settings)
    event_type = {
        "sent": AuditEventType.EMAIL_SENT,
        "simulated": AuditEventType.EMAIL_SIMULATED,
        "failed": AuditEventType.EMAIL_FAILED,
    }[result["status"]]
    record_audit(db, case_id=case.id, event_type=event_type, metadata=result)
    return result


def generate_receipt_best_effort(db: Session, case: RecoveryCase) -> None:
    """LLM Decision Receipt is never on the critical path (FR-15): any
    failure here is logged and swallowed, execution proceeds regardless.
    """
    settings = get_settings()
    try:
        provider = get_provider(case.provider)
        action = ActionType(case.recommended_action) if case.recommended_action else None
        preview = safety_gate.evaluate(case, action, provider=provider, settings=settings) if action else None
        case.approval_required = bool(preview and preview.requires_human_approval)
        policy_checks = dict(preview.checks) if preview else {}
        if preview and preview.block_reason:
            policy_checks["block_reason"] = preview.block_reason.value
        llm_receipt.generate_receipt(db, case, settings=settings, policy_checks=policy_checks)
    except Exception:  # noqa: BLE001
        logger.exception("Decision Receipt generation failed for case %s; continuing", case.id)


def execute_case_for_pipeline(db: Session, case: RecoveryCase, *, actor: str = "system") -> dict:
    """Dispatch to the owning pipeline's execute_case. Callers (approval
    workflow, /cases/{id}/execute) never need to know which pipeline a case
    belongs to."""
    from app.domain.enums import PipelineType

    if case.pipeline == PipelineType.PAYMENT_FAILURE.value:
        from app.pipelines import payment_failure

        return payment_failure.execute_case(db, case, actor=actor)
    if case.pipeline == PipelineType.CHECKOUT_ABANDONMENT.value:
        from app.pipelines import checkout_abandonment

        return checkout_abandonment.execute_case(db, case, actor=actor)
    if case.pipeline == PipelineType.MANDATE_FAILURE.value:
        from app.pipelines import mandate_failure

        return mandate_failure.execute_case(db, case, actor=actor)
    return {"status": "unsupported_pipeline", "pipeline": case.pipeline}
