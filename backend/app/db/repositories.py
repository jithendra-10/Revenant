"""Thin data-access helpers shared by ingestion, pipelines, and services.

Keeping these in one place means the state machine and audit trail can't be
bypassed by a service writing directly to `RecoveryCase.status`.
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import (
    ActionRecord,
    AuditLog,
    DecisionReceipt,
    EventStore,
    RecoveryCase,
    RecoveryLedger,
    TrackedOrder,
)
from app.domain.enums import TERMINAL_STATUSES, AuditEventType, CaseStatus, PipelineType
from app.domain.state_machine import assert_valid_transition
from app.providers.base import PaymentEvent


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
        event_metadata=metadata,
        result=result,
        correlation_id=correlation_id,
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
) -> RecoveryCase:
    from_status = CaseStatus(case.status)
    try:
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


def _status_audit_event(status: CaseStatus) -> AuditEventType:
    mapping = {
        CaseStatus.ENRICHED: AuditEventType.CASE_ENRICHED,
        CaseStatus.RECOVERED: AuditEventType.CASE_RECOVERED,
        CaseStatus.MANDATE_RECOVERED: AuditEventType.CASE_RECOVERED,
        CaseStatus.SUPPRESSED: AuditEventType.CASE_SUPPRESSED,
        CaseStatus.STOPPED: AuditEventType.CASE_STOPPED,
    }
    return mapping.get(status, AuditEventType.STATUS_CHANGED)


def find_case_for_payment(db: Session, event: PaymentEvent) -> RecoveryCase | None:
    """The case a payment event belongs to. Tried in order: the payment, the
    order, then the case id our own payment link carried."""
    cases = select(RecoveryCase).where(RecoveryCase.provider == event.provider)
    for column, value in ((RecoveryCase.payment_id, event.payment_id), (RecoveryCase.order_id, event.order_id)):
        if value:
            case = db.scalar(cases.where(column == value).order_by(RecoveryCase.created_at.desc()).limit(1))
            if case:
                return case
    return db.scalar(cases.where(RecoveryCase.id == event.case_id)) if event.case_id else None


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


def mark_event_processed(db: Session, event: EventStore, case_id: str | None = None) -> None:
    event.processed = True
    if case_id:
        event.case_id = case_id
    db.flush()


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


def record_action(
    db: Session,
    *,
    case_id: str,
    action_type: str,
    status: str,
    external_ref: str | None = None,
    payload: dict | None = None,
    result: dict | None = None,
    idempotency_key: str | None = None,
) -> ActionRecord:
    record = ActionRecord(
        case_id=case_id,
        action_type=action_type,
        status=status,
        external_ref=external_ref,
        payload=payload,
        result=result,
        idempotency_key=idempotency_key,
    )
    db.add(record)
    db.flush()
    return record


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


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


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
