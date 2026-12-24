"""The state of the queued work, from the database."""
from datetime import timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import ActionRecord, EventStore, RecoveryCase, utcnow
from app.domain.enums import WorkStatus

_OPEN = (WorkStatus.PENDING.value, WorkStatus.RUNNING.value, WorkStatus.FAILED.value)
_SAMPLE = 1000


def _quantile(values: list[float], q: float) -> float | None:
    return round(sorted(values)[min(int(len(values) * q), len(values) - 1)], 3) if values else None


def queue_state(db: Session) -> dict:
    now = utcnow()
    queues = {}
    for name, model, created in (
        ("events", EventStore, EventStore.received_at),
        ("actions", ActionRecord, ActionRecord.created_at),
    ):
        counts = dict(
            db.execute(select(model.status, func.count()).where(model.status.in_(_OPEN)).group_by(model.status)).all()
        )
        # Work that is planned for later, such as a message in the morning, is not late.
        since = func.coalesce(model.next_attempt_at, created)
        oldest = db.scalar(
            select(func.min(since)).where(
                model.status == WorkStatus.PENDING.value,
                or_(model.next_attempt_at.is_(None), model.next_attempt_at <= now),
            )
        )
        if oldest is not None and oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        queues[name] = {
            **{status: counts.get(status, 0) for status in _OPEN},
            "oldest_due_seconds": round(max((now - oldest).total_seconds(), 0), 1) if oldest else 0,
        }

    finished = db.execute(
        select(EventStore.received_at, EventStore.finished_at)
        .where(EventStore.status == WorkStatus.DONE.value, EventStore.finished_at > now - timedelta(hours=1))
        .order_by(EventStore.finished_at.desc())
        .limit(_SAMPLE)
    ).all()
    seconds = [(end - start).total_seconds() for start, end in finished]
    return {
        "queues": queues,
        "webhooks_last_hour": {
            "sample": len(seconds),
            "p50_seconds": _quantile(seconds, 0.5),
            "p95_seconds": _quantile(seconds, 0.95),
        },
    }


def cases_by_status(db: Session) -> dict[str, int]:
    return dict(db.execute(select(RecoveryCase.status, func.count()).group_by(RecoveryCase.status)).all())
