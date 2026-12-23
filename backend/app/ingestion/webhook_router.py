"""POST /webhooks/razorpay -- FR-1, FR-2, FR-3.

Signature verification happens before any database write. Idempotency is
checked before pipeline dispatch. Pipeline dispatch failures do not mark the
event processed, so a Razorpay retry safely reprocesses it.
"""
import logging

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.repositories import mark_event_processed, record_audit
from app.db.session import get_db
from app.domain.enums import AuditEventType
from app.ingestion.event_store import DuplicateEventError, record_new_event
from app.ingestion.signature_validator import verify_signature

logger = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])

SUPPORTED_EVENTS = {
    "payment.failed",
    "payment.captured",
    "subscription.charged.failed",
    "subscription.charged",
}


@router.post("/webhooks/razorpay")
async def receive_razorpay_webhook(
    request: Request,
    response: Response,
    x_razorpay_signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    raw_body = await request.body()

    if not verify_signature(raw_body, x_razorpay_signature, settings.razorpay_webhook_secret):
        record_audit(
            db,
            case_id=None,
            event_type=AuditEventType.SIGNATURE_REJECTED,
            metadata={"reason": "invalid_or_missing_signature"},
        )
        db.commit()
        response.status_code = 400
        return {"error": {"code": "INVALID_SIGNATURE", "message": "Signature verification failed"}}

    payload = await request.json()
    event_type = payload.get("event")
    event_id = payload.get("id") or payload.get("event_id")

    if not event_type or not event_id:
        response.status_code = 400
        return {"error": {"code": "MALFORMED_EVENT", "message": "Missing event type or id"}}

    try:
        result = process_verified_event(db, event_type=event_type, event_id=event_id, payload=payload)
    except Exception:
        db.rollback()
        logger.exception("Webhook dispatch failed for event_id=%s", event_id)
        response.status_code = 500
        return {"error": {"code": "DISPATCH_FAILED", "message": "Processing failed, safe to retry"}}

    return {"data": result}


def process_verified_event(db: Session, *, event_type: str, event_id: str, payload: dict) -> dict:
    """Everything that happens once a webhook's signature is already trusted.

    Reused directly by the demo endpoints so they exercise the exact same
    idempotency + dispatch path as a real Razorpay webhook, minus the HTTP
    signature check (which is meaningless for a same-process trusted call).
    """
    record_audit(
        db,
        case_id=None,
        event_type=AuditEventType.WEBHOOK_RECEIVED,
        metadata={"event_type": event_type, "event_id": event_id},
    )
    record_audit(
        db, case_id=None, event_type=AuditEventType.SIGNATURE_VERIFIED, metadata={"event_id": event_id}
    )

    try:
        event = record_new_event(db, event_id=event_id, event_type=event_type, payload=payload)
    except DuplicateEventError:
        record_audit(
            db,
            case_id=None,
            event_type=AuditEventType.DUPLICATE_SUPPRESSED,
            metadata={"event_id": event_id},
        )
        db.commit()
        return {"status": "duplicate_suppressed"}

    db.commit()

    if event_type not in SUPPORTED_EVENTS:
        return {"status": "ignored", "event_type": event_type}

    case_id = _dispatch_event(db, event_type=event_type, payload=payload)
    mark_event_processed(db, event, case_id=case_id)
    db.commit()

    return {"status": "accepted", "event_type": event_type, "case_id": case_id}


def _dispatch_event(db: Session, *, event_type: str, payload: dict) -> str | None:
    from app.pipelines import mandate_failure, payment_failure
    from app.services import outcome

    entity = payload.get("payload", {})

    if event_type == "payment.failed":
        case = payment_failure.handle_payment_failed(db, entity=entity)
        return case.id if case else None
    if event_type == "payment.captured":
        return outcome.handle_payment_captured(db, entity=entity)
    if event_type == "subscription.charged.failed":
        case = mandate_failure.handle_subscription_charged_failed(db, entity=entity)
        return case.id if case else None
    if event_type == "subscription.charged":
        return outcome.handle_subscription_charged(db, entity=entity)
    logger.info("Unhandled but supported event %s stored only", event_type)
    return None
