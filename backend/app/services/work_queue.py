"""The database is the queue. `event_store` holds webhooks still to process and
`action_records` holds actions still to carry out.

A worker first claims a row with one conditional UPDATE, so only one worker can
win. If it then stops without finishing, the claim runs out and another worker
takes the row again. That means work can start twice but is never lost, so
every piece of work must be safe to repeat.
"""
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.db.models import QueueFields, utcnow
from app.domain.enums import WorkStatus
from app.redact import redact

# Longer than any one piece of work can take (every network call has a timeout).
LOCK_SECONDS = 180
MAX_ATTEMPTS = 8
_FIRST_DELAY_SECONDS = 30
_MAX_DELAY_SECONDS = 3600


def _is_due(model: type[QueueFields], now: datetime):
    waiting = and_(
        model.status == WorkStatus.PENDING.value,
        or_(model.next_attempt_at.is_(None), model.next_attempt_at <= now),
    )
    abandoned = and_(model.status == WorkStatus.RUNNING.value, model.locked_until <= now)
    return or_(waiting, abandoned)


def due_ids(db: Session, model, order_by, *, now: datetime | None = None, where=(), limit: int = 100) -> list[str]:
    stmt = select(model.id).where(_is_due(model, now or utcnow()), *where).order_by(order_by).limit(limit)
    return list(db.scalars(stmt))


def claim(db: Session, model, row_id: str, *, now: datetime | None = None) -> bool:
    """True if this worker now owns the row. The claim is committed."""
    now = now or utcnow()
    result = db.execute(
        update(model)
        .where(model.id == row_id, _is_due(model, now))
        .values(
            status=WorkStatus.RUNNING.value,
            attempts=model.attempts + 1,
            locked_until=now + timedelta(seconds=LOCK_SECONDS),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def finish(row: QueueFields, status: str) -> None:
    row.status = status
    row.locked_until = None
    row.next_attempt_at = None
    row.finished_at = utcnow()


def wait_until(row: QueueFields, when: datetime, reason: str) -> None:
    """Not allowed yet. This is not a failure, so it does not use up an attempt."""
    row.status = WorkStatus.PENDING.value
    row.locked_until = None
    row.next_attempt_at = when
    row.last_error = reason
    row.attempts -= 1


def fail_attempt(row: QueueFields, error: str, *, permanent: bool = False) -> bool:
    """Plan another try, or give up. Returns True when it gave up."""
    row.last_error = redact(error)[:500]
    if permanent or row.attempts >= MAX_ATTEMPTS:
        finish(row, WorkStatus.FAILED.value)
        return True
    delay = min(_FIRST_DELAY_SECONDS * 2 ** (row.attempts - 1), _MAX_DELAY_SECONDS)
    row.status = WorkStatus.PENDING.value
    row.locked_until = None
    row.next_attempt_at = utcnow() + timedelta(seconds=delay)
    return False


def requeue(row: QueueFields) -> None:
    """A person, or the provider sending an event again, asks for a new start."""
    row.status = WorkStatus.PENDING.value
    row.attempts = 0
    row.next_attempt_at = None
    row.locked_until = None
    row.finished_at = None
