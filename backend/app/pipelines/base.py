"""What every pipeline shares: opening a case, passing the Safety Gate and
starting the recommended action. Keeping it in one place means approval and
escalation never differ between pipelines.
"""
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import ActionRecord, RecoveryCase
from app.db.repositories import create_case, queue_action, record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, BlockReason, CaseStatus, WorkStatus
from app.providers.registry import get_provider
from app.services import fraud, outcome, safety_gate

logger = logging.getLogger(__name__)


def open_case(db: Session, *, dedupe_key: str, **fields) -> RecoveryCase:
    """`dedupe_key` names what the case is about. The database allows one case
    per key, so two events at the same moment cannot open two."""
    case = create_case(db, dedupe_key=dedupe_key, status=CaseStatus.DETECTED.value, **fields)
    if outcome.has_pausing_dispute(db, None, case.customer_email):
        case.dispute_flag = True
        record_audit(db, case_id=case.id, event_type=AuditEventType.RECOVERY_PAUSED, metadata={"reason": "dispute"})
    return case


def handle_gate_block(db: Session, case: RecoveryCase, result: safety_gate.SafetyGateResult) -> dict:
    """Audit + transition a case the Safety Gate blocked."""
    reason = result.block_reason
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.SAFETY_GATE_BLOCKED,
        metadata={"block_reason": reason.value, "checks": result.checks},
    )
    if result.requires_human_approval:
        case.approval_required = True
        transition_case(db, case, CaseStatus.APPROVAL_REQUIRED, metadata={"block_reason": reason.value})
        record_audit(db, case_id=case.id, event_type=AuditEventType.APPROVAL_REQUESTED)
    elif reason in {BlockReason.CONFIDENCE_BELOW_THRESHOLD, BlockReason.FRAUD_RISK_HIGH}:
        transition_case(db, case, CaseStatus.ESCALATED, metadata={"block_reason": reason.value})
    elif reason == BlockReason.PROVIDER_STILL_RETRYING:
        # Normally the provider's event wakes the case. This is in case it gets lost.
        case.clock_from = datetime.now(timezone.utc)
        _queue_resume(db, case, result.retry_after)
    db.flush()
    return {"status": "blocked", "block_reason": reason.value}


def _queue_resume(db: Session, case: RecoveryCase, when: datetime) -> None:
    waiting = select(ActionRecord.id).where(
        ActionRecord.case_id == case.id,
        ActionRecord.action_type == ActionType.RESUME_CASE.value,
        ActionRecord.status == WorkStatus.PENDING.value,
    )
    if db.scalar(waiting) is None:
        key = f"resume-{case.id}-{int(when.timestamp())}"
        queue_action(db, case, ActionType.RESUME_CASE, key=key, not_before=when)


def execute_with_receipt(db: Session, case: RecoveryCase) -> None:
    """The first run of a new case. The receipt explains the gate's answer as it
    was before the action, and its text is written later: it never delays the
    action (FR-15)."""
    provider = get_provider(case.provider)
    action = ActionType(case.recommended_action)
    risk = fraud.check_case(db, case)
    preview = safety_gate.evaluate(case, action, provider=provider, settings=get_settings(), fraud=risk)
    case.approval_required = preview.requires_human_approval
    policy_checks = dict(preview.checks)
    if preview.block_reason:
        policy_checks["block_reason"] = preview.block_reason.value
    if risk.signals:
        policy_checks["fraud_signals"] = [s.detail for s in risk.signals]

    execute_case(db, case)
    queue_action(
        db,
        case,
        ActionType.GENERATE_RECEIPT,
        key=f"receipt-{case.id}-{case.attempt_count}",
        payload={"policy_checks": policy_checks},
    )


def execute_case(db: Session, case: RecoveryCase, *, actor: str = "system") -> dict:
    """Pass the Safety Gate and queue the recommended action. Nothing outside
    our database happens here; services/actions.py does that after the commit."""
    if not case.recommended_action:
        return {"status": "no_action_proposed"}
    action = ActionType(case.recommended_action)
    settings = get_settings()
    provider = get_provider(case.provider)
    result = safety_gate.evaluate(
        case,
        action,
        provider=provider,
        settings=settings,
        already_approved=case.status == CaseStatus.ACTION_APPROVED.value,
        fraud=fraud.check_case(db, case),
    )
    if not result.allowed:
        return handle_gate_block(db, case, result)
    record_audit(
        db, case_id=case.id, event_type=AuditEventType.SAFETY_GATE_PASSED, metadata={"checks": result.checks}
    )
    case.attempt_count += 1

    if action == ActionType.ROUTE_TO_SUPPORT:
        _record_executed(db, case, action, actor)
        transition_case(db, case, CaseStatus.ESCALATED, actor=actor, metadata={"reason": "routed_to_support"})
        return {"status": "escalated", "action": action.value}

    transition_case(db, case, CaseStatus.ACTION_EXECUTED, actor=actor)
    key = f"{case.id}-{case.attempt_count}"
    if action == ActionType.CREATE_PAYMENT_LINK:
        lifetime = settings.default_link_expiry_hours * 3600
        if provider.max_link_seconds:
            lifetime = min(lifetime, provider.max_link_seconds)
        payload = {
            "amount": case.amount,
            "currency": case.currency,
            # Fixed now, so that a repeated request is exactly the same request.
            "expires_at": int(time.time()) + lifetime,
            "actor": actor,
        }
        queue_action(db, case, action, key=key, payload=payload)
    elif action == ActionType.RETRY_MANDATE:
        queue_action(db, case, action, key=f"retry-{key}", payload={"actor": actor})
    else:  # WAIT_AND_RECHECK and SUGGEST_ALTERNATE_METHOD need nothing from the provider
        _record_executed(db, case, action, actor)
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        if action == ActionType.SUGGEST_ALTERNATE_METHOD and case.customer_email:
            queue_action(db, case, ActionType.SEND_EMAIL_RECOVERY, key=f"email-{key}")
    return {"status": "started", "action": action.value}


def _record_executed(db: Session, case: RecoveryCase, action: ActionType, actor: str) -> None:
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.ACTION_EXECUTED,
        actor=actor,
        metadata={"action": action.value},
    )
