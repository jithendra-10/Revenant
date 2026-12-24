"""Thin data-access helpers shared by ingestion, pipelines, and services.

Keeping these in one place means the state machine and audit trail can't be
bypassed by a service writing directly to `RecoveryCase.status`.
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import audit_chain  # noqa: F401 -- seals the audit rows at every commit; do not remove
from app.db.models import (
    ActionRecord,
    AuditLog,
    DecisionReceipt,
    RecoveryCase,
    RecoveryLedger,
    TrackedOrder,
)
from app.domain.enums import (
    TERMINAL_STATUSES,
    ActionType,
    AuditEventType,
    CaseStatus,
    PipelineType,
    WorkStatus,
)
from app.domain.state_machine import assert_valid_transition
from app.providers.base import PaymentEvent
from app.monitoring import request_id
from app.redact import redact_all


def record_audit(
    db: Session,
    *,
    case_id: str | None,
    event_type: AuditEventType,
    actor: str = "system",
    before_state: str | None = None,
    after_state: str | None = None,
    metadata: dict | None = None,
    result: str | None = None,
    correlation_id: str | None = None,
) -> AuditLog:
    entry = AuditLog(
        case_id=case_id,
        event_type=event_type.value,
        actor=actor,
        before_state=before_state,
        after_state=after_state,
        event_metadata=redact_all(metadata),  # free text; it can never be removed later
        result=result,
        correlation_id=correlation_id or request_id.get(),  # none in the background worker
    )
    db.add(entry)
    db.flush()
    return entry


def create_case(db: Session, **fields) -> RecoveryCase:
    fields.setdefault("demo_data", get_settings().demo_mode)
    case = RecoveryCase(**fields)
    db.add(case)
    db.flush()
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.CASE_CREATED,
        after_state=case.status,
        metadata={"pipeline": case.pipeline, "provider": case.provider, "amount": case.amount},
    )
    return case


def get_case(db: Session, case_id: str) -> RecoveryCase | None:
    return db.get(RecoveryCase, case_id)


def list_cases(
    db: Session, *, pipeline: str | None = None, status: str | None = None, limit: int = 200
) -> list[RecoveryCase]:
    stmt = select(RecoveryCase).order_by(RecoveryCase.created_at.desc()).limit(limit)
    if pipeline:
        stmt = stmt.where(RecoveryCase.pipeline == pipeline)
    if status:
        stmt = stmt.where(RecoveryCase.status == status)
    return list(db.scalars(stmt))


def transition_case(
    db: Session,
    case: RecoveryCase,
    to_status: CaseStatus,
    *,
    actor: str = "system",
    correlation_id: str | None = None,
    metadata: dict | None = None,
    force: bool = False,
) -> RecoveryCase:
    """`force` is for a verified payment, which counts whatever stage the case
    has reached."""
    from_status = CaseStatus(case.status)
    try:
        if not force:
            assert_valid_transition(from_status, to_status)
    except Exception:
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.ILLEGAL_TRANSITION,
            actor=actor,
            before_state=case.status,
            after_state=to_status.value,
            metadata=metadata,
            correlation_id=correlation_id,
        )
        raise
    case.status = to_status.value
    if to_status in TERMINAL_STATUSES:
        _on_close(db, case)
    db.flush()
    record_audit(
        db,
        case_id=case.id,
        event_type=_status_audit_event(to_status),
        actor=actor,
        before_state=from_status.value,
        after_state=to_status.value,
        metadata=metadata,
        correlation_id=correlation_id,
    )
    return case


def _on_close(db: Session, case: RecoveryCase) -> None:
    withdraw_link(db, case)
    if case.pipeline == PipelineType.MANDATE_FAILURE.value:
        case.dedupe_key = None  # next month's charge can fail too


def withdraw_link(db: Session, case: RecoveryCase) -> None:
    """The customer must not be able to pay through this link any more."""
    if case.active_payment_link_id:
        queue_link_cancellation(db, case, case.active_payment_link_id)
        case.active_payment_link_id = None


def queue_link_cancellation(db: Session, case: RecoveryCase, link_id: str) -> None:
    queue_action(
        db, case, ActionType.CANCEL_PAYMENT_LINK, key=f"cancel-{case.provider}-{link_id}", payload={"link_id": link_id}
    )


def _status_audit_event(status: CaseStatus) -> AuditEventType:
    mapping = {
        CaseStatus.ENRICHED: AuditEventType.CASE_ENRICHED,
        CaseStatus.RECOVERED: AuditEventType.CASE_RECOVERED,
        CaseStatus.MANDATE_RECOVERED: AuditEventType.CASE_RECOVERED,
        CaseStatus.SUPPRESSED: AuditEventType.CASE_SUPPRESSED,
        CaseStatus.STOPPED: AuditEventType.CASE_STOPPED,
    }
    return mapping.get(status, AuditEventType.STATUS_CHANGED)


def payment_key(provider: str, payment_id: str) -> str:
    """The dedupe_key of a case about a payment that has no order."""
    return f"{provider}:payment:{payment_id}"


def order_key(provider: str, order_id: str) -> str:
    return f"{provider}:order:{order_id}"


def find_case_for_payment(db: Session, event: PaymentEvent) -> RecoveryCase | None:
    """The case a payment event belongs to. Tried in order: the payment, the
    order, the payment that failed first (a recovered case holds the payment
    that worked), then the case id our own payment link carried."""
    cases = select(RecoveryCase).where(RecoveryCase.provider == event.provider)
    for column, value in ((RecoveryCase.payment_id, event.payment_id), (RecoveryCase.order_id, event.order_id)):
        if value:
            case = db.scalar(cases.where(column == value).order_by(RecoveryCase.created_at.desc()).limit(1))
            if case:
                return case
    if event.payment_id:
        case = db.scalar(cases.where(RecoveryCase.dedupe_key == payment_key(event.provider, event.payment_id)))
        if case:
            return case
    return db.scalar(cases.where(RecoveryCase.id == event.case_id)) if event.case_id else None


def find_mandate_case_for_invoice(db: Session, event: PaymentEvent) -> RecoveryCase | None:
    """The newest case for this subscription invoice, open or closed."""
    if not event.invoice_id:
        return None
    return db.scalar(
        select(RecoveryCase)
        .where(RecoveryCase.provider == event.provider, RecoveryCase.invoice_id == event.invoice_id)
        .order_by(RecoveryCase.created_at.desc())
        .limit(1)
    )


def find_open_mandate_case(db: Session, event: PaymentEvent) -> RecoveryCase | None:
    return db.scalar(
        select(RecoveryCase)
        .where(
            RecoveryCase.provider == event.provider,
            RecoveryCase.subscription_id == event.subscription_id,
            RecoveryCase.pipeline == PipelineType.MANDATE_FAILURE.value,
            RecoveryCase.status.not_in([s.value for s in TERMINAL_STATUSES]),
        )
        .order_by(RecoveryCase.created_at.desc())
        .limit(1)
    )


def record_ledger_entry(
    db: Session,
    *,
    case_id: str,
    provider: str,
    payment_id: str | None,
    pipeline: str,
    original_amount: int,
    recovered_amount: int,
    currency: str,
    verified_by: str,
    action: str | None = None,
    verification_event_id: str | None = None,
    demo_data: bool = True,
    simulated: bool = False,
) -> RecoveryLedger:
    entry = RecoveryLedger(
        case_id=case_id,
        provider=provider,
        payment_id=payment_id,
        pipeline=pipeline,
        verified_by=verified_by,
        original_amount=original_amount,
        recovered_amount=recovered_amount,
        currency=currency,
        action=action,
        verification_event_id=verification_event_id,
        demo_data=demo_data,
        simulated=simulated,
    )
    db.add(entry)
    db.flush()
    return entry


def queue_action(
    db: Session,
    case: RecoveryCase,
    action_type: ActionType,
    *,
    key: str,
    payload: dict | None = None,
    not_before: datetime | None = None,
) -> ActionRecord:
    """Record the intent to act. services/actions.py carries it out after this
    transaction is committed. The same key never makes a second action."""
    existing = db.scalar(select(ActionRecord).where(ActionRecord.idempotency_key == key))
    if existing:
        return existing
    action = ActionRecord(
        case_id=case.id,
        action_type=action_type.value,
        status=WorkStatus.PENDING.value,
        payload=payload or {},
        idempotency_key=key,
        next_attempt_at=not_before,
    )
    db.add(action)
    db.flush()
    return action


def save_receipt(db: Session, receipt: DecisionReceipt) -> DecisionReceipt:
    db.add(receipt)
    db.flush()
    return receipt


def get_receipt(db: Session, receipt_id: str) -> DecisionReceipt | None:
    return db.get(DecisionReceipt, receipt_id)


def latest_receipt_for_case(db: Session, case_id: str) -> DecisionReceipt | None:
    stmt = (
        select(DecisionReceipt)
        .where(DecisionReceipt.case_id == case_id)
        .order_by(DecisionReceipt.generated_at.desc())
        .limit(1)
    )
    return db.scalar(stmt)


def latest_receipt_ids(db: Session, case_ids: list[str]) -> dict[str, str]:
    """case_id -> newest receipt id, in one query."""
    stmt = (
        select(DecisionReceipt.case_id, DecisionReceipt.id)
        .where(DecisionReceipt.case_id.in_(case_ids))
        .order_by(DecisionReceipt.generated_at.asc())
    )
    return {case_id: receipt_id for case_id, receipt_id in db.execute(stmt)}


def list_actions_for_case(db: Session, case_id: str) -> list[ActionRecord]:
    stmt = select(ActionRecord).where(ActionRecord.case_id == case_id).order_by(ActionRecord.created_at.asc())
    return list(db.scalars(stmt))


def create_tracked_order(
    db: Session,
    *,
    provider: str,
    order_id: str,
    amount: int,
    currency: str,
    customer_email: str | None = None,
    customer_phone: str | None = None,
) -> TrackedOrder:
    tracked = TrackedOrder(
        provider=provider,
        order_id=order_id,
        amount=amount,
        currency=currency,
        customer_email=customer_email,
        customer_phone=customer_phone,
    )
    db.add(tracked)
    db.flush()
    return tracked


def list_scannable_orders(db: Session, *, older_than: datetime, newer_than: datetime) -> list[TrackedOrder]:
    """Orders still PENDING and inside the abandonment window (spec 7.3:
    created 30-90 minutes ago)."""
    stmt = select(TrackedOrder).where(
        TrackedOrder.scan_status == "PENDING",
        TrackedOrder.created_at <= older_than,
        TrackedOrder.created_at >= newer_than,
    )
    return list(db.scalars(stmt))
