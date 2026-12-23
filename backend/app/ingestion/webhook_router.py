"""POST /webhooks/{provider} -- FR-1, FR-2, FR-3.

Signature verification happens before anything in the body is trusted.
Idempotency is checked before pipeline dispatch. Pipeline dispatch failures do
not mark the event processed, so a retry by the provider safely reprocesses it.
"""
import json
import logging

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.db.repositories import mark_event_processed, record_audit
from app.db.session import get_db
from app.domain.enums import AuditEventType
from app.ingestion.event_store import DuplicateEventError, record_new_event
from app.providers.base import EventKind, MalformedEventError, PaymentEvent
from app.providers.registry import get_provider

logger = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])


async def _raw_body(request: Request) -> bytes:
    return await request.body()


# Not async: checking a PayPal signature and running a pipeline both wait on
# the network, which must not hold up other requests.
@router.post("/webhooks/{provider_name}")
def receive_webhook(
    provider_name: str,
    request: Request,
    response: Response,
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

    try:
        result = process_verified_event(db, event, payload=payload)
    except Exception:
        db.rollback()
        logger.exception("Webhook dispatch failed for %s event_id=%s", provider_name, event.event_id)
        response.status_code = 500
        return {"error": {"code": "DISPATCH_FAILED", "message": "Processing failed, safe to retry"}}

    return {"data": result}


def process_verified_event(db: Session, event: PaymentEvent, *, payload: dict) -> dict:
    """Everything that happens once a webhook's signature is already trusted.
    The demo endpoints use it too, so they take the same path as a real event.
    """
    ids = {"provider": event.provider, "event_id": event.event_id}
    record_audit(
        db,
        case_id=None,
        event_type=AuditEventType.WEBHOOK_RECEIVED,
        metadata={**ids, "event_type": event.event_type},
    )
    record_audit(db, case_id=None, event_type=AuditEventType.SIGNATURE_VERIFIED, metadata=ids)

    try:
        stored = record_new_event(
            db, provider=event.provider, event_id=event.event_id, event_type=event.event_type, payload=payload
        )
    except DuplicateEventError:
        record_audit(db, case_id=None, event_type=AuditEventType.DUPLICATE_SUPPRESSED, metadata=ids)
        db.commit()
        return {"status": "duplicate_suppressed"}

    db.commit()

    case_id = _dispatch_event(db, event)
    mark_event_processed(db, stored, case_id=case_id)
    db.commit()

    if event.kind == EventKind.OTHER:
        return {"status": "ignored", "event_type": event.event_type}
    return {"status": "accepted", "event_type": event.event_type, "case_id": case_id}


def _dispatch_event(db: Session, event: PaymentEvent) -> str | None:
    from app.pipelines import mandate_failure, payment_failure
    from app.services import outcome

    if event.kind == EventKind.PAYMENT_FAILED:
        case = payment_failure.handle_payment_failed(db, event)
        return case.id if case else None
    if event.kind == EventKind.PAYMENT_CAPTURED:
        return outcome.handle_payment_captured(db, event)
    if event.kind == EventKind.SUBSCRIPTION_CHARGE_FAILED:
        case = mandate_failure.handle_subscription_charge_failed(db, event)
        return case.id if case else None
    if event.kind == EventKind.SUBSCRIPTION_CHARGED:
        return outcome.handle_subscription_charged(db, event)
    return None
