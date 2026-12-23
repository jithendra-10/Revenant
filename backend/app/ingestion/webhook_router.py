"""POST /webhooks/{provider} -- FR-1, FR-2, FR-3.

Signature verification happens before anything in the body is trusted. The
event is then stored and answered at once; it is processed after the answer is
sent. If that fails, or this process stops, the worker finds it in the queue.
"""
import json
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy.orm import Session

from app.db.repositories import record_audit
from app.db.session import SessionLocal, get_db
from app.domain.enums import AuditEventType
from app.ingestion.events import describe, process_event, receive_event
from app.providers.base import MalformedEventError
from app.providers.registry import get_provider

logger = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])


async def _raw_body(request: Request) -> bytes:
    return await request.body()


def _process_in_background(stored_id: str) -> None:
    with SessionLocal() as db:
        process_event(db, stored_id)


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
    background.add_task(_process_in_background, stored.id)
    return {"data": describe(stored, is_new=is_new)}
