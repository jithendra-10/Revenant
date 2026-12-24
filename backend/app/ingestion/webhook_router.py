"""POST /webhooks/{provider} -- FR-1, FR-2, FR-3.

Signature verification happens before anything in the body is trusted. The
event is then stored and answered at once; it is processed after the answer is
sent. If that fails, or this process stops, the worker finds it in the queue.
"""
import json
import logging
import threading

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.repositories import record_audit
from app.db.session import SessionLocal, get_db
from app.domain.enums import AuditEventType
from app.ingestion.events import describe, has_due_events, process_next_events, receive_event
from app.providers.base import MalformedEventError
from app.providers.registry import get_provider

logger = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])


async def _raw_body(request: Request) -> bytes:
    return await request.body()


_workers = threading.BoundedSemaphore(get_settings().webhooks_at_once)


def _process_in_background() -> None:
    """Works through the queue, oldest first. If enough others already do, the
    new event is left to them. It was saved before this, so they either see it
    in the queue or, after they let go, in the last look below."""
    waiting = True
    while waiting and _workers.acquire(blocking=False):
        try:
            with SessionLocal() as db:
                while process_next_events(db, limit=get_settings().webhooks_at_once):
                    pass
        finally:
            _workers.release()
        with SessionLocal() as db:
            waiting = has_due_events(db)


# Not async: checking a PayPal signature waits on the network, which must not
# hold up other requests.
@router.post("/webhooks/{provider_name}")
def receive_webhook(
    provider_name: str,
    request: Request,
    response: Response,
    background: BackgroundTasks,
    raw_body: bytes = Depends(_raw_body),
    db: Session = Depends(get_db),
):
    provider = get_provider(provider_name)

    if not provider.verify_webhook(raw_body, request.headers):
        record_audit(
            db,
            case_id=None,
            event_type=AuditEventType.SIGNATURE_REJECTED,
            metadata={"provider": provider_name, "reason": "invalid_or_missing_signature"},
        )
        db.commit()
        response.status_code = 400
        return {"error": {"code": "INVALID_SIGNATURE", "message": "Signature verification failed"}}

    try:
        payload = json.loads(raw_body)
        event = provider.parse_event(raw_body, request.headers)
    except (MalformedEventError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("Malformed %s webhook: %s", provider_name, type(exc).__name__)
        response.status_code = 400
        return {"error": {"code": "MALFORMED_EVENT", "message": "The event is missing required fields"}}

    stored, is_new = receive_event(db, event, payload=payload)
    background.add_task(_process_in_background)
    return {"data": describe(stored, is_new=is_new)}
