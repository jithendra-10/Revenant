"""Durable webhook idempotency, backed by the DB unique constraint on
`EventStore.event_id` -- this is the source of truth (FR-3), not Redis TTLs,
so it survives worker restarts and Redis evictions.

An event is only "duplicate" once it has been fully processed. An event that
was recorded but never reached `processed=True` (e.g. the process crashed
mid-dispatch) is safe to reprocess on retry -- this preserves Razorpay's own
webhook retry semantics instead of permanently swallowing a failed delivery.
"""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import EventStore


class DuplicateEventError(Exception):
    def __init__(self, event_id: str):
        self.event_id = event_id
        super().__init__(f"Duplicate event: {event_id}")


def record_new_event(db: Session, *, event_id: str, event_type: str, payload: dict) -> EventStore:
    """Get-or-create the event row for `event_id`.

    Raises DuplicateEventError only if the event was already fully processed.
    """
    existing = db.scalar(select(EventStore).where(EventStore.event_id == event_id))
    if existing is not None:
        if existing.processed:
            raise DuplicateEventError(event_id)
        return existing

    event = EventStore(event_id=event_id, event_type=event_type, payload=payload)
    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
    except IntegrityError as exc:
        # Lost a race with a concurrent request inserting the same event_id.
        existing = db.scalar(select(EventStore).where(EventStore.event_id == event_id))
        if existing is None or existing.processed:
            raise DuplicateEventError(event_id) from exc
        return existing
    return event
