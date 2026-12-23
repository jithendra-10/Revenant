"""Demo/testing utility endpoints (spec sections 26, 29, 32).

Not part of the production API surface -- lets the pitch demo and test
suite trigger events without a real payment provider. The simulated provider
writes and signs a webhook in its own format, and that webhook then goes
through the same checks as a real one. Every response is tagged
demo_data=true. With DEMO_MODE off these endpoints answer 404.
"""
import json
import uuid
from datetime import timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import api_error, get_case_or_404
from app.db.models import Dispute, EventStore, LedgerTransaction, RecoveryCase
from app.db.repositories import create_tracked_order
from app.db.session import get_db
from app.domain.enums import ActionType, CaseStatus, PipelineType
from app.domain.money import from_inr_paise
from app.ingestion.events import describe, process_event, receive_event
from app.providers.base import DisputeState, EventKind, PaymentEvent
from app.providers.registry import get_provider, get_simulator
from app.providers.simulated import LinkClosedError, SimulatedFailure, SimulatedProvider, Webhook
from app.services import books, maintenance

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
    # Processed before answering, unlike a real webhook, so that the caller
    # gets the case at once.
    return _process(db, event, payload=json.loads(webhook.body))


def _process(db: Session, event: PaymentEvent, *, payload: dict) -> dict:
    stored, is_new = receive_event(db, event, payload=payload)
    stored_id = stored.id
    process_event(db, stored_id)
    stored = db.get(EventStore, stored_id, populate_existing=True)
    return {"data": describe(stored, is_new=is_new), "meta": {"demo_data": True}}


def _new_phone() -> str:
    return f"+9190{uuid.uuid4().int % 10**8:08d}"


def _new_customer() -> str:
    """Another person each time: one customer only gets a few messages a day."""
    return f"demo.{uuid.uuid4().hex[:8]}@example.com"


class ReplayPaymentFailedRequest(DemoRequest):
    payment_id: str | None = None
    order_id: str | None = None
    method: str = "upi"
    error_code: str | None = None
    error_source: str | None = None
    error_step: str | None = None
    error_reason: str = "otp_not_completed"
    customer_email: str | None = Field(default_factory=_new_customer)
    customer_phone: str | None = Field(default_factory=_new_phone)
    card: str | None = None  # any text; the same text is the same card or UPI id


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
        card=body.card,
    )
    return _deliver(db, body.provider, webhook)


@router.post("/fraud/card_testing")
def simulate_card_testing(body: DemoRequest, db: Session = Depends(get_db)):
    """Somebody tries ten stolen cards with small payments. Returns the last case."""
    simulator = get_simulator(body.provider)
    money = _money(body, simulator, 9900)
    email, attack = _new_customer(), uuid.uuid4().hex[:8]
    answers = [
        _deliver(
            db,
            body.provider,
            simulator.fail_payment(
                SimulatedFailure("otp_not_completed"), **money, method="card", email=email, card=f"{attack}-{number}"
            ),
        )
        for number in range(10)
    ]
    return answers[-1]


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
        try:
            webhook = simulator.pay_link(case.active_payment_link_id, **money, case_id=case.id)
        except LinkClosedError as exc:
            raise api_error(409, "LINK_CLOSED", f"The payment link is {exc}") from exc
    else:
        webhook = simulator.pay(**money, payment_id=case.payment_id, order_id=case.order_id, case_id=case.id)
    return _deliver(db, case.provider, webhook)


def _recovered_payment(db: Session, case: RecoveryCase) -> LedgerTransaction:
    payment = db.scalar(
        select(LedgerTransaction).where(
            LedgerTransaction.case_id == case.id, LedgerTransaction.kind == books.PAYMENT
        )
    )
    if payment is None:
        raise api_error(409, "NOT_PAID", "Nothing was paid for this case yet")
    if payment.created_at.replace(tzinfo=timezone.utc).timestamp() < get_simulator(case.provider).started_at:
        raise api_error(409, "FORGOTTEN", "The simulated provider was restarted and no longer has this payment")
    return payment


class RefundRequest(BaseModel):
    amount: int | None = None  # smallest unit; default: all that is left


@router.post("/cases/{case_id}/refund")
def simulate_refund(case_id: str, body: RefundRequest = RefundRequest(), db: Session = Depends(get_db)):
    """The merchant gives a recovered payment back, fully or partly."""
    case = get_case_or_404(db, case_id)
    payment = _recovered_payment(db, case)
    left = books.balance_of(db, case.provider, payment.payment_id)
    amount = body.amount or left
    if not 0 < amount <= left:
        raise api_error(409, "NOTHING_TO_REFUND", "That is more than what is left of this payment")
    webhook = get_simulator(case.provider).refund(payment.payment_id, amount=amount, currency=payment.currency)
    return _deliver(db, case.provider, webhook)


class DisputeRequest(BaseModel):
    state: DisputeState = DisputeState.OPEN


@router.post("/cases/{case_id}/dispute")
def simulate_dispute(case_id: str, body: DisputeRequest = DisputeRequest(), db: Session = Depends(get_db)):
    """The customer disputes a recovered payment. Send WON, LOST or CLOSED
    afterwards to end that dispute."""
    case = get_case_or_404(db, case_id)
    payment = _recovered_payment(db, case)
    current = db.scalar(
        select(Dispute).where(
            Dispute.case_id == case.id, Dispute.state.in_([DisputeState.OPEN.value, DisputeState.INQUIRY.value])
        )
    )
    starts = body.state in {DisputeState.OPEN, DisputeState.INQUIRY}
    if not starts and current is None:
        raise api_error(409, "NO_DISPUTE", "This case has no open dispute")
    amount = current.amount if current else books.balance_of(db, case.provider, payment.payment_id)
    if amount <= 0:
        raise api_error(409, "NOTHING_TO_DISPUTE", "All of this payment was already given back")
    webhook = get_simulator(case.provider).dispute(
        payment.payment_id,
        body.state,
        amount=amount,
        currency=payment.currency,
        dispute_id=current.dispute_id if current else None,
    )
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
    return _process(db, event, payload={})


class CreateOrderRequest(DemoRequest):
    customer_email: str | None = Field(default_factory=_new_customer)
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

    result = maintenance.scan_and_close(
        db,
        min_age_minutes=min_age_minutes,
        max_age_minutes=max_age_minutes,
        expire_after_hours=body.expire_after_hours,
    )
    return {"data": result, "meta": {"demo_data": True}}


class MandateFailedRequest(DemoRequest):
    subscription_id: str | None = None
    payment_method: str = "card"
    subscription_status: str | None = None  # default: a charge failed and may be retried
    error_code: str | None = None
    error_reason: str = "expired_card"
    customer_email: str | None = Field(default_factory=_new_customer)
    customer_phone: str | None = Field(default_factory=_new_phone)


@router.post("/mandates/fail")
def replay_mandate_failed(body: MandateFailedRequest, db: Session = Depends(get_db)):
    simulator = get_simulator(body.provider)
    status = body.subscription_status
    if status is None and body.provider == "razorpay" and body.error_reason == "expired_card":
        # Razorpay keeps retrying by itself for some days. Show the moment after
        # that, when Revenant may step in.
        status = "halted"
    webhook = simulator.fail_subscription(
        SimulatedFailure(body.error_reason, body.error_code),
        **_money(body, simulator, 500000),
        subscription_id=body.subscription_id,
        status=status,
        method=body.payment_method,
        email=body.customer_email,
        phone=body.customer_phone,
    )
    return _deliver(db, body.provider, webhook)


class StopMandateRequest(BaseModel):
    cancelled: bool = False


@router.post("/cases/{case_id}/stop_subscription")
def simulate_subscription_stopped(
    case_id: str, body: StopMandateRequest = StopMandateRequest(), db: Session = Depends(get_db)
):
    """The provider gives up charging, or the customer cancels the subscription."""
    case = get_case_or_404(db, case_id)
    if case.pipeline != PipelineType.MANDATE_FAILURE.value:
        raise api_error(409, "NO_SUBSCRIPTION", "This case is not about a subscription")
    webhook = get_simulator(case.provider).stop_subscription(case.subscription_id, cancelled=body.cancelled)
    return _deliver(db, case.provider, webhook)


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
