"""Webhook events, from arrival to result (FR-1, FR-3).

`receive_event` only stores the event, so the provider gets its answer at once.
`process_event` does the work. Everything one event causes inside our database
-- the case, its status, the ledger, the actions to carry out -- is one
transaction together with marking the event as done. A crash therefore leaves
either all of it or none of it.
"""
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import EventStore, RecoveryCase
from app.db.repositories import record_audit
from app.domain.enums import AuditEventType, WorkStatus
from app.providers.base import EventKind, PaymentEvent
from app.services import actions, work_queue

logger = logging.getLogger(__name__)


def receive_event(db: Session, event: PaymentEvent, *, payload: dict) -> tuple[EventStore, bool]:
    """Store an event whose signature was checked. The second value is False
    when we already have it. Commits."""
    ids = {"provider": event.provider, "event_id": event.event_id}
    record_audit(
        db,
        case_id=None,
        event_type=AuditEventType.WEBHOOK_RECEIVED,
        metadata={**ids, "event_type": event.event_type},
    )
    record_audit(db, case_id=None, event_type=AuditEventType.SIGNATURE_VERIFIED, metadata=ids)

    lookup = select(EventStore).where(EventStore.provider == event.provider, EventStore.event_id == event.event_id)
    stored = db.scalar(lookup)
    if stored is None:
        stored = EventStore(
            provider=event.provider,
            event_id=event.event_id,
            event_type=event.event_type,
            payload=payload,
            normalized=event.to_json(),
            status=WorkStatus.PENDING.value,
        )
        db.add(stored)
        try:
            db.commit()
            return stored, True
        except IntegrityError:  # the same event arrived twice at the same moment
            db.rollback()
            stored = db.scalar(lookup)

    record_audit(db, case_id=None, event_type=AuditEventType.DUPLICATE_SUPPRESSED, metadata=ids)
    if stored.status == WorkStatus.FAILED.value:
        stored.normalized = event.to_json()
        work_queue.requeue(stored)  # the provider sent it again, so give it another chance
    db.commit()
    return stored, False


def process_event(db: Session, stored_id: str, *, now: datetime | None = None) -> bool:
    """False if another worker has it, or it is not due."""
    if not work_queue.claim(db, EventStore, stored_id, now=now):
        return False
    stored = db.get(EventStore, stored_id)
    try:
        event = PaymentEvent.from_json(stored.normalized)
        stored.case_id = _dispatch(db, event)
        work_queue.finish(stored, WorkStatus.DONE.value)
        stored.last_error = None
        case_id = stored.case_id
        db.commit()
    except Exception as exc:  # noqa: BLE001 - it is retried, and a person sees it if it keeps failing
        db.rollback()
        logger.exception("Processing event %s failed", stored_id)
        stored = db.get(EventStore, stored_id, populate_existing=True)
        if work_queue.fail_attempt(stored, f"{type(exc).__name__}: {exc}"):
            record_audit(
                db,
                case_id=None,
                event_type=AuditEventType.EVENT_FAILED,
                metadata={"provider": stored.provider, "event_id": stored.event_id, "reason": stored.last_error},
            )
        db.commit()
        return True
    if case_id:
        actions.run_case_actions(db, case_id)
        actions.run_link_cancellations(db)
    return True


def process_due_events(db: Session, *, now: datetime | None = None) -> int:
    ids = work_queue.due_ids(db, EventStore, EventStore.received_at, now=now)
    return sum(process_event(db, stored_id, now=now) for stored_id in ids)


def process_next_events(db: Session, *, limit: int) -> int:
    """How many of the oldest due events were found. Others may take some of them first."""
    ids = work_queue.due_ids(db, EventStore, EventStore.received_at, limit=limit)
    for stored_id in ids:
        process_event(db, stored_id)
    return len(ids)


def has_due_events(db: Session) -> bool:
    return bool(work_queue.due_ids(db, EventStore, EventStore.received_at, limit=1))


def _dispatch(db: Session, event: PaymentEvent) -> str | None:
    from app.pipelines import mandate_failure, payment_failure
    from app.services import fraud, outcome

    match event.kind:
        case EventKind.PAYMENT_FAILED:
            case_ = payment_failure.handle_payment_failed(db, event)
            return case_.id if case_ else None
        case EventKind.PAYMENT_CAPTURED:
            case_id = outcome.handle_payment_captured(db, event)
            fraud.record_attempt(db, event, db.get(RecoveryCase, case_id) if case_id else None)
            return case_id
        case EventKind.SUBSCRIPTION_CHARGE_FAILED:
            case_ = mandate_failure.handle_subscription_charge_failed(db, event)
            return case_.id if case_ else None
        case EventKind.SUBSCRIPTION_CHARGED:
            return outcome.handle_subscription_charged(db, event)
        case EventKind.SUBSCRIPTION_STOPPED:
            case_id = outcome.handle_subscription_stopped(db, event)
            if case_id is None and event.amount:
                # The first thing we hear about this subscription.
                case_ = mandate_failure.handle_subscription_charge_failed(db, event)
                case_id = case_.id if case_ else None
            return case_id
        case EventKind.REFUNDED | EventKind.REFUND_FAILED:
            return outcome.handle_refund(db, event, failed=event.kind == EventKind.REFUND_FAILED)
        case EventKind.DISPUTE:
            return outcome.handle_dispute(db, event)
    return None


def describe(stored: EventStore, *, is_new: bool) -> dict:
    """The answer to whoever delivered the event."""
    if not is_new:
        status = "duplicate_suppressed"
    elif stored.normalized["kind"] == EventKind.OTHER.value:
        status = "ignored"
    else:
        status = "accepted"
    result = {"status": status, "event_type": stored.event_type}
    if status == "accepted":
        result |= {"queue_id": stored.id, "processing": stored.status, "case_id": stored.case_id}
    return result
