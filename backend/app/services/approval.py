"""Human approval workflow (spec section 16 / FR-10).

Approval never bypasses the Safety Gate -- it only lifts the
APPROVAL_REQUIRED block. The gate re-runs immediately before execution with
`already_approved=True` inside execute_case.
"""
from sqlalchemy.orm import Session

from app.db.models import Approval, RecoveryCase
from app.db.repositories import record_audit, transition_case
from app.domain.enums import AuditEventType, CaseStatus
from app.redact import redact


def approve_case(
    db: Session, case: RecoveryCase, *, actor: str, reason: str | None, receipt_id: str | None = None
) -> dict:
    reason = redact(reason) if reason else None
    approval = Approval(case_id=case.id, actor=actor, decision="approved", reason=reason, receipt_id=receipt_id)
    db.add(approval)
    db.flush()
    transition_case(db, case, CaseStatus.ACTION_APPROVED, actor=actor, metadata={"reason": reason})
    record_audit(db, case_id=case.id, event_type=AuditEventType.APPROVED, actor=actor, metadata={"reason": reason})

    from app.pipelines.base import execute_case  # deferred: avoid import cycle

    execution_result = execute_case(db, case, actor=actor)
    return {"approval_id": approval.id, "execution_result": execution_result}


def reject_case(db: Session, case: RecoveryCase, *, actor: str, reason: str | None) -> Approval:
    reason = redact(reason) if reason else None
    approval = Approval(case_id=case.id, actor=actor, decision="rejected", reason=reason)
    db.add(approval)
    db.flush()
    transition_case(db, case, CaseStatus.STOPPED, actor=actor, metadata={"reason": reason})
    record_audit(db, case_id=case.id, event_type=AuditEventType.REJECTED, actor=actor, metadata={"reason": reason})
    return approval
