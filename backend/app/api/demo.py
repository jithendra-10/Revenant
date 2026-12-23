"""Demo/testing utility endpoints (spec sections 26, 29, 32).

Not part of the production API surface -- lets the pitch demo and test
suite trigger events without a real payment provider. The simulated provider
writes and signs a webhook in its own format, and that webhook then goes
through the same checks as a real one. Every response is tagged
demo_data=true. With DEMO_MODE off these endpoints answer 404.
"""
import json
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.common import api_error, get_case_or_404
from app.db.repositories import create_tracked_order
from app.db.session import get_db
from app.domain.enums import ActionType, CaseStatus
from app.domain.money import from_inr_paise
from app.ingestion.webhook_router import process_verified_event
from app.pipelines import checkout_abandonment
from app.providers.base import EventKind, PaymentEvent
from app.providers.registry import get_provider, get_simulator
from app.providers.simulated import SimulatedFailure, SimulatedProvider, Webhook

router = APIRouter(prefix="/demo", tags=["demo"])


class DemoRequest(BaseModel):
    provider: str = "razorpay"
    currency: str | None = None  # default: the provider's usual one
    amount: int | None = None  # smallest unit


def _money(body: DemoRequest, simulator: SimulatedProvider, default_paise: int) -> dict:
    """Without an amount, use about the same value in the chosen currency."""
    currency = (body.currency or simulator.default_currency).upper()
    amount = body.amount or round(from_inr_paise(default_paise, currency) or 5000)
    return {"amount": amount, "currency": currency}


def _deliver(db: Session, provider_name: str, webhook: Webhook) -> dict:
    provider = get_provider(provider_name)
    if not provider.verify_webhook(webhook.body, webhook.headers):
        raise RuntimeError(f"The simulated {provider_name} webhook failed its own signature check")
    event = provider.parse_event(webhook.body, webhook.headers)
    result = process_verified_event(db, event, payload=json.loads(webhook.body))
    return {"data": result, "meta": {"demo_data": True}}


class ReplayPaymentFailedRequest(DemoRequest):
    payment_id: str | None = None
    order_id: str | None = None
    method: str = "upi"
    error_code: str | None = None
    error_source: str | None = None
    error_step: str | None = None
    error_reason: str = "otp_not_completed"
    customer_email: str | None = "demo.customer@example.com"
    customer_phone: str | None = "+919999999999"


@router.post("/events/replay")
def replay_payment_failed(body: ReplayPaymentFailedRequest, db: Session = Depends(get_db)):
    simulator = get_simulator(body.provider)
    webhook = simulator.fail_payment(
        SimulatedFailure(body.error_reason, body.error_code, body.error_source, body.error_step),
        **_money(body, simulator, 480000),
        payment_id=body.payment_id,
        order_id=body.order_id,
        method=body.method,
        email=body.customer_email,
        phone=body.customer_phone,
    )
    return _deliver(db, body.provider, webhook)


class CapturePaymentRequest(DemoRequest):
    payment_id: str
    order_id: str | None = None
    case_id: str | None = None


@router.post("/payment/capture")
def capture_payment(body: CapturePaymentRequest, db: Session = Depends(get_db)):
    simulator = get_simulator(body.provider)
    webhook = simulator.pay(
        **_money(body, simulator, 480000), payment_id=body.payment_id, order_id=body.order_id, case_id=body.case_id
    )
    return _deliver(db, body.provider, webhook)


@router.post("/cases/{case_id}/pay")
def simulate_case_payment(case_id: str, db: Session = Depends(get_db)):
    """Simulates the customer paying this case in full, whichever pipeline and
    action it is on."""
    case = get_case_or_404(db, case_id)
    if case.status != CaseStatus.PAYMENT_PENDING.value:
        raise api_error(409, "NOT_AWAITING_PAYMENT", f"This case is not waiting for a payment (status {case.status})")

    simulator = get_simulator(case.provider)
    money = {"amount": case.amount, "currency": case.currency}
    if case.recommended_action == ActionType.RETRY_MANDATE.value:
        webhook = simulator.charge_subscription(case.subscription_id, **money)
    elif case.active_payment_link_id:
        webhook = simulator.pay_link(case.active_payment_link_id, **money, case_id=case.id)
    else:
        webhook = simulator.pay(**money, payment_id=case.payment_id, order_id=case.order_id, case_id=case.id)
    return _deliver(db, case.provider, webhook)


class DuplicateWebhookRequest(BaseModel):
    provider: str = "razorpay"
    event_id: str
    event_type: str = "payment.failed"


@router.post("/webhook/duplicate")
def replay_duplicate(body: DuplicateWebhookRequest, db: Session = Depends(get_db)):
    get_simulator(body.provider)  # 404 unless this is a demo
    event = PaymentEvent(
        provider=body.provider, event_id=body.event_id, event_type=body.event_type, kind=EventKind.OTHER
    )
    return {
        "data": process_verified_event(db, event, payload={}),
        "meta": {"demo_data": True, "note": "Sends an event id again to show that it is ignored"},
    }


class CreateOrderRequest(DemoRequest):
    customer_email: str | None = "demo.abandoned@example.com"
    customer_phone: str | None = None


@router.post("/orders/create")
def create_order(body: CreateOrderRequest, db: Session = Depends(get_db)):
    """Pipeline B: creates an order and adds it to the local scan watchlist."""
    money = _money(body, get_simulator(body.provider), 350000)
    order = get_provider(body.provider).create_order(**money, reference=uuid.uuid4().hex[:10])

    tracked = create_tracked_order(
        db,
        provider=body.provider,
        order_id=order.id,
        **money,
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


class MandateFailedRequest(DemoRequest):
    subscription_id: str | None = None
    payment_method: str = "card"
    subscription_status: str | None = None  # default: a charge failed and may be retried
    error_code: str | None = None
    error_reason: str = "expired_card"
    customer_email: str | None = "demo.subscriber@example.com"
    customer_phone: str | None = "+919999999999"


@router.post("/mandates/fail")
def replay_mandate_failed(body: MandateFailedRequest, db: Session = Depends(get_db)):
    simulator = get_simulator(body.provider)
    webhook = simulator.fail_subscription(
        SimulatedFailure(body.error_reason, body.error_code),
        **_money(body, simulator, 500000),
        subscription_id=body.subscription_id,
        status=body.subscription_status,
        method=body.payment_method,
        email=body.customer_email,
        phone=body.customer_phone,
    )
    return _deliver(db, body.provider, webhook)


class MandateRetrySuccessRequest(DemoRequest):
    subscription_id: str
    payment_id: str | None = None


@router.post("/mandates/retry_success")
def replay_mandate_retry_success(body: MandateRetrySuccessRequest, db: Session = Depends(get_db)):
    """Simulates the mandate finally recharging successfully (RETRY_MANDATE
    path). For a case with a payment link, use /demo/cases/{id}/pay."""
    simulator = get_simulator(body.provider)
    webhook = simulator.charge_subscription(
        body.subscription_id, **_money(body, simulator, 500000), payment_id=body.payment_id
    )
    return _deliver(db, body.provider, webhook)
