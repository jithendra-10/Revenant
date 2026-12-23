"""Demo/testing utility endpoints (spec sections 26, 29, 32).

Not part of the production API surface -- lets the pitch demo and test
suite trigger events deterministically without real Razorpay webhooks.
Every response is tagged demo_data=true.
"""
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.common import api_error, get_case_or_404
from app.db.session import get_db
from app.domain.enums import ActionType, CaseStatus
from app.ingestion.webhook_router import process_verified_event
from app.services.razorpay_gateway import MockRazorpayGateway, get_gateway

router = APIRouter(prefix="/demo", tags=["demo"])


class ReplayPaymentFailedRequest(BaseModel):
    payment_id: str | None = None
    order_id: str | None = None
    amount: int = 480000
    currency: str = "INR"
    method: str = "upi"
    error_code: str = "BAD_REQUEST_ERROR"
    error_source: str = "customer"
    error_step: str = "payment_authorization"
    error_reason: str = "otp_not_completed"
    customer_email: str | None = "demo.customer@example.com"
    customer_phone: str | None = "+919999999999"


@router.post("/events/replay")
def replay_payment_failed(body: ReplayPaymentFailedRequest, db: Session = Depends(get_db)):
    payment_id = body.payment_id or f"pay_demo_{uuid.uuid4().hex[:12]}"
    order_id = body.order_id or f"order_demo_{uuid.uuid4().hex[:12]}"
    event_id = f"evt_demo_{uuid.uuid4().hex[:12]}"

    payload = {
        "event": "payment.failed",
        "id": event_id,
        "payload": {
            "payment": {
                "entity": {
                    "id": payment_id,
                    "order_id": order_id,
                    "amount": body.amount,
                    "currency": body.currency,
                    "method": body.method,
                    "error_code": body.error_code,
                    "error_source": body.error_source,
                    "error_step": body.error_step,
                    "error_reason": body.error_reason,
                    "email": body.customer_email,
                    "contact": body.customer_phone,
                }
            }
        },
    }
    result = process_verified_event(db, event_type="payment.failed", event_id=event_id, payload=payload)
    return {"data": result, "meta": {"demo_data": True}}


class CapturePaymentRequest(BaseModel):
    payment_id: str
    order_id: str | None = None
    case_id: str | None = None
    amount: int | None = None
    currency: str = "INR"


@router.post("/payment/capture")
def capture_payment(body: CapturePaymentRequest, db: Session = Depends(get_db)):
    gateway = get_gateway()
    if isinstance(gateway, MockRazorpayGateway):
        if not gateway.has_payment(body.payment_id):
            gateway.seed_payment(
                body.payment_id,
                order_id=body.order_id,
                amount=body.amount or 480000,
                currency=body.currency,
                status="failed",
            )
        gateway.mark_payment_captured(body.payment_id)

    payment_entity: dict = {"id": body.payment_id, "currency": body.currency}
    if body.amount is not None:
        payment_entity["amount"] = body.amount
    if body.order_id:
        payment_entity["order_id"] = body.order_id
    if body.case_id:
        # Needed for Pipeline C's CREATE_PAYMENT_LINK path, which has no
        # order_id/known payment_id to match on -- see services/outcome.py.
        payment_entity["notes"] = {"case_id": body.case_id}

    event_id = f"evt_demo_capture_{uuid.uuid4().hex[:12]}"
    payload = {"event": "payment.captured", "id": event_id, "payload": {"payment": {"entity": payment_entity}}}
    result = process_verified_event(db, event_type="payment.captured", event_id=event_id, payload=payload)
    return {"data": result, "meta": {"demo_data": True}}


@router.post("/cases/{case_id}/pay")
def simulate_case_payment(case_id: str, db: Session = Depends(get_db)):
    """Simulates the customer paying this case in full, whichever pipeline and
    action it is on, through the same event path as a real payment."""
    case = get_case_or_404(db, case_id)
    if case.status != CaseStatus.PAYMENT_PENDING.value:
        raise api_error(409, "NOT_AWAITING_PAYMENT", f"This case is not waiting for a payment (status {case.status})")

    if case.recommended_action == ActionType.RETRY_MANDATE.value:
        return replay_mandate_retry_success(
            MandateRetrySuccessRequest(subscription_id=case.subscription_id, amount=case.amount, currency=case.currency),
            db,
        )
    return capture_payment(
        CapturePaymentRequest(
            payment_id=case.payment_id or f"pay_demo_{uuid.uuid4().hex[:12]}",
            order_id=case.order_id,
            case_id=case.id,
            amount=case.amount,
            currency=case.currency,
        ),
        db,
    )


class DuplicateWebhookRequest(BaseModel):
    event_id: str
    event_type: str = "payment.failed"


@router.post("/webhook/duplicate")
def replay_duplicate(body: DuplicateWebhookRequest, db: Session = Depends(get_db)):
    result = process_verified_event(
        db,
        event_type=body.event_type,
        event_id=body.event_id,
        payload={"event": body.event_type, "id": body.event_id, "payload": {}},
    )
    return {
        "data": result,
        "meta": {"demo_data": True, "note": "Replays event_id verbatim to exercise idempotency suppression"},
    }


class CreateOrderRequest(BaseModel):
    amount: int = 350000
    currency: str = "INR"
    customer_email: str | None = "demo.abandoned@example.com"
    customer_phone: str | None = None
    receipt: str | None = None


@router.post("/orders/create")
def create_order(body: CreateOrderRequest, db: Session = Depends(get_db)):
    """Pipeline B: creates an order and adds it to the local scan watchlist
    (Razorpay does not push an order-created webhook by default)."""
    from app.db.repositories import create_tracked_order

    gateway = get_gateway()
    order = gateway.create_order(
        amount=body.amount,
        currency=body.currency,
        receipt=body.receipt or f"receipt_{uuid.uuid4().hex[:10]}",
        notes={"demo": True},
    )

    tracked = create_tracked_order(
        db,
        order_id=order["id"],
        amount=body.amount,
        currency=body.currency,
        customer_email=body.customer_email,
        customer_phone=body.customer_phone,
    )
    db.commit()
    return {
        "data": {"order_id": tracked.order_id, "tracked_order_id": tracked.id, "amount": tracked.amount},
        "meta": {"demo_data": True},
    }


class RunScannerRequest(BaseModel):
    force: bool = True
    expire_after_hours: float | None = None


@router.post("/scanner/run")
def run_scanner(body: RunScannerRequest, db: Session = Depends(get_db)):
    """Pipeline B: manually trigger the abandonment scan (spec 7.3 normally
    runs this every 15 minutes via Celery beat). `force=True` (default)
    ignores the 30-90 minute production window so demo/test orders are
    immediately scannable."""
    from app.pipelines import checkout_abandonment

    if body.force:
        min_age_minutes, max_age_minutes = 0, 10**9
    else:
        min_age_minutes, max_age_minutes = 30, 90

    result = checkout_abandonment.run_scan_and_expire(
        db,
        min_age_minutes=min_age_minutes,
        max_age_minutes=max_age_minutes,
        expire_after_hours=body.expire_after_hours if body.expire_after_hours is not None else 2.0,
    )
    db.commit()
    return {"data": result, "meta": {"demo_data": True}}


class MandateFailedRequest(BaseModel):
    subscription_id: str | None = None
    amount: int = 500000
    currency: str = "INR"
    payment_method: str = "card"
    subscription_status: str = "active"
    error_code: str = "CARD_EXPIRED_ERROR"
    error_reason: str = "expired_card"
    customer_email: str | None = "demo.subscriber@example.com"
    customer_phone: str | None = "+919999999999"


@router.post("/mandates/fail")
def replay_mandate_failed(body: MandateFailedRequest, db: Session = Depends(get_db)):
    subscription_id = body.subscription_id or f"sub_demo_{uuid.uuid4().hex[:12]}"
    payment_id = f"pay_demo_{uuid.uuid4().hex[:12]}"
    event_id = f"evt_demo_{uuid.uuid4().hex[:12]}"

    payload = {
        "event": "subscription.charged.failed",
        "id": event_id,
        "payload": {
            "subscription": {
                "entity": {"id": subscription_id, "status": body.subscription_status, "plan_id": "plan_demo"}
            },
            "payment": {
                "entity": {
                    "id": payment_id,
                    "amount": body.amount,
                    "currency": body.currency,
                    "method": body.payment_method,
                    "error_code": body.error_code,
                    "error_reason": body.error_reason,
                    "email": body.customer_email,
                    "contact": body.customer_phone,
                }
            },
        },
    }
    result = process_verified_event(db, event_type="subscription.charged.failed", event_id=event_id, payload=payload)
    return {"data": result, "meta": {"demo_data": True}}


class MandateRetrySuccessRequest(BaseModel):
    subscription_id: str
    payment_id: str | None = None
    amount: int | None = None
    currency: str = "INR"


@router.post("/mandates/retry_success")
def replay_mandate_retry_success(body: MandateRetrySuccessRequest, db: Session = Depends(get_db)):
    """Simulates the mandate finally recharging successfully (RETRY_MANDATE
    path). For the CREATE_PAYMENT_LINK path, use /demo/payment/capture with
    case_id instead."""
    gateway = get_gateway()
    if isinstance(gateway, MockRazorpayGateway) and gateway.has_subscription(body.subscription_id):
        gateway.mark_subscription_charged(body.subscription_id)

    payment_id = body.payment_id or f"pay_demo_retry_{uuid.uuid4().hex[:12]}"
    payment_entity: dict = {"id": payment_id, "currency": body.currency}
    if body.amount is not None:
        payment_entity["amount"] = body.amount

    event_id = f"evt_demo_mandate_success_{uuid.uuid4().hex[:12]}"
    payload = {
        "event": "subscription.charged",
        "id": event_id,
        "payload": {
            "subscription": {"entity": {"id": body.subscription_id}},
            "payment": {"entity": payment_entity},
        },
    }
    result = process_verified_event(db, event_type="subscription.charged", event_id=event_id, payload=payload)
    return {"data": result, "meta": {"demo_data": True}}
