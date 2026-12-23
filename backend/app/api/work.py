"""The work queues: what is waiting, what failed for good, and trying it again."""
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.common import api_error
from app.api.security import may_operate
from app.api.serializers import iso
from app.db.models import ActionRecord, EventStore
from app.db.repositories import record_audit
from app.db.session import get_db
from app.domain.enums import AuditEventType, WorkStatus
from app.ingestion.events import process_event
from app.services import actions, work_queue
from app.services.auth import CurrentUser

router = APIRouter(tags=["work queues"])

_OPEN = (WorkStatus.PENDING.value, WorkStatus.RUNNING.value, WorkStatus.FAILED.value)


def _optional_iso(value: datetime | None) -> str | None:
    return iso(value) if value else None


def _item(row: EventStore | ActionRecord) -> dict:
    is_event = isinstance(row, EventStore)
    return {
        "id": row.id,
        "kind": "event" if is_event else "action",
        "name": row.event_type if is_event else row.action_type,
        "case_id": row.case_id,
        "status": row.status,
        "attempts": row.attempts,
        "last_error": row.last_error,
        "next_attempt_at": _optional_iso(row.next_attempt_at),
        "created_at": iso(row.received_at if is_event else row.created_at),
    }


@router.get("/queue")
def get_queue(db: Session = Depends(get_db)):
    items, counts = [], {status: 0 for status in _OPEN}
    for model, created in ((EventStore, EventStore.received_at), (ActionRecord, ActionRecord.created_at)):
        for status, count in db.execute(
            select(model.status, func.count()).where(model.status.in_(_OPEN)).group_by(model.status)
        ):
            counts[status] += count
        for status in _OPEN:
            items += db.scalars(select(model).where(model.status == status).order_by(created.desc()).limit(50))
    return {"data": [_item(row) for row in items], "meta": counts}


@router.get("/events/{stored_id}")
def get_event(stored_id: str, db: Session = Depends(get_db)):
    row = db.get(EventStore, stored_id)
    if not row:
        raise api_error(404, "NOT_FOUND", f"No event {stored_id}")
    return {"data": _item(row)}


@router.post("/queue/{kind}/{row_id}/retry")
def retry(
    kind: str, row_id: str, user: CurrentUser = Depends(may_operate), db: Session = Depends(get_db)
):
    """Give failed work a new start, after someone has fixed the cause."""
    model = {"event": EventStore, "action": ActionRecord}.get(kind)
    row = db.get(model, row_id) if model else None
    if row is None:
        raise api_error(404, "NOT_FOUND", f"No {kind} {row_id}")
    if row.status != WorkStatus.FAILED.value:
        raise api_error(409, "NOT_FAILED", f"Only failed work can be retried (status {row.status})")
    if kind == "event" and row.normalized is None:
        raise api_error(409, "CANNOT_RETRY", "This event is from an older version. Send it again from the provider.")
    record_audit(
        db,
        case_id=row.case_id,
        event_type=AuditEventType.MANUAL_REQUEST,
        actor=user.username,
        metadata={"request": "retry", kind: row_id},
    )
    work_queue.requeue(row)
    db.commit()
    if kind == "event":
        process_event(db, row_id)
    else:
        actions.run_action(db, row_id)
    return {"data": _item(db.get(model, row_id, populate_existing=True))}
