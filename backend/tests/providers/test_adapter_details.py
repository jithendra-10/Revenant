"""What each adapter must get right about its own provider."""
import hashlib
import hmac
import json
import time

import httpx
import pytest

from app.domain.money import format_money, from_inr_paise, to_inr_paise, to_major, to_minor
from app.providers.base import EventKind, ProviderError, SubscriptionStatus
from app.providers.registry import get_provider, get_simulator
from app.providers.simulated import SimulatedFailure

LOW_BALANCE = SimulatedFailure("insufficient_balance")
USD = {"amount": 4800, "currency": "USD"}


def test_money_uses_the_right_number_of_decimals():
    assert to_minor("48.10", "USD") == 4810
    assert to_minor("500", "JPY") == 500
    assert to_major(500, "JPY") == 500
    assert format_money(500, "JPY") == "JPY 500"
    assert format_money(480000, "INR") == "₹4,800.00"
    assert to_inr_paise(100, "USD") == 9000  # one dollar at 90
    assert from_inr_paise(9000, "USD") == 100
    assert to_inr_paise(100, "SGD") is None


# --- Razorpay ---------------------------------------------------------------


def _razorpay_event(event: dict) -> tuple[bytes, dict]:
    body = json.dumps(event).encode()
    secret = get_simulator("razorpay").secret
    return body, {"x-razorpay-signature": hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}


def test_razorpay_event_id_comes_from_the_header():
    body, headers = _razorpay_event({"event": "payment.failed", "payload": {}})
    provider = get_provider("razorpay")
    assert provider.parse_event(body, {**headers, "x-razorpay-event-id": "evt_1"}).event_id == "evt_1"
    without = provider.parse_event(body, headers).event_id
    assert without == provider.parse_event(body, headers).event_id  # the same body is the same event
    assert without.startswith("sha256_")


@pytest.mark.parametrize(
    ("event", "kind"),
    [
        ("subscription.pending", EventKind.SUBSCRIPTION_CHARGE_FAILED),  # it will retry
        ("subscription.halted", EventKind.SUBSCRIPTION_STOPPED),  # it gave up
    ],
)
def test_razorpay_failed_charges_are_pending_or_halted(event, kind):
    body, headers = _razorpay_event({"event": event, "payload": {"subscription": {"entity": {"id": "sub_1"}}}})
    assert get_provider("razorpay").parse_event(body, headers).kind == kind


def test_razorpay_has_no_retry_api():
    simulator, provider = get_simulator("razorpay"), get_provider("razorpay")
    simulator.fail_subscription(LOW_BALANCE, amount=480000, currency="INR", subscription_id="sub_1")
    simulator.requests.clear()
    assert provider.retry_subscription("sub_1", max_amount=480000, idempotency_key="k").status == "scheduled_by_provider"
    assert simulator.requests == []


# --- Stripe -----------------------------------------------------------------


def _stripe_signature(body: bytes, timestamp: int) -> str:
    secret = get_simulator("stripe").secret.encode()
    return hmac.new(secret, f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def test_stripe_refuses_old_signatures_and_accepts_a_rolled_secret():
    provider, now = get_provider("stripe"), int(time.time())
    good, old = _stripe_signature(b"{}", now), _stripe_signature(b"{}", now - 600)
    assert provider.verify_webhook(b"{}", {"stripe-signature": f"t={now},v1={'0' * 64},v1={good}"})
    assert not provider.verify_webhook(b"{}", {"stripe-signature": f"t={now - 600},v1={old}"})
    assert not provider.verify_webhook(b"{}", {"stripe-signature": f"t={now},v0={good}"})
    assert not provider.verify_webhook(b"{}", {"stripe-signature": f"t=²,v1={good}"})


def test_stripe_link_lasts_less_than_a_day_and_carries_the_case():
    simulator = get_simulator("stripe")
    link = get_provider("stripe").create_payment_link(
        **USD, description="d", expires_at=int(time.time()) + 72 * 3600, case_id="case_1", idempotency_key="k"
    )
    assert link.expires_at <= time.time() + 24 * 3600
    assert simulator.requests[-1][2]["payment_intent_data[metadata][case_id]"] == "case_1"


def test_stripe_retry_reports_a_decline_and_never_charges_more():
    simulator, provider = get_simulator("stripe"), get_provider("stripe")
    simulator.fail_subscription(LOW_BALANCE, **USD, subscription_id="sub_1")
    assert provider.fetch_subscription("sub_1").failure.reason == "insufficient_funds"
    assert provider.retry_subscription("sub_1", max_amount=4799, idempotency_key="k").status == "not_sent"
    simulator.declines_next_retry = True
    result = provider.retry_subscription("sub_1", max_amount=4800, idempotency_key="k")
    assert (result.status, result.reason) == ("declined", "insufficient_funds")


def test_stripe_unpaid_checkout_is_not_a_payment():
    simulator = get_simulator("stripe")
    session = simulator._session(**USD, case_id=None, expires_at=0)
    event = simulator._event("checkout.session.completed", session)
    assert get_provider("stripe").parse_event(event.body, event.headers).kind == EventKind.OTHER


# --- PayPal -----------------------------------------------------------------


def test_paypal_part_paid_invoice_is_not_recovered():
    simulator, provider = get_simulator("paypal"), get_provider("paypal")
    paid = json.loads(simulator.pay_link("INV2-1", **USD, case_id="case_1").body)["resource"]
    full = simulator._event("INVOICING.INVOICE.PAID", paid)
    part = simulator._event("INVOICING.INVOICE.PAID", {"invoice": {**paid["invoice"], "status": "PARTIALLY_PAID"}})
    event = provider.parse_event(full.body, full.headers)
    assert (event.kind, event.case_id, event.amount) == (EventKind.PAYMENT_CAPTURED, "case_1", 4800)
    assert provider.parse_event(part.body, part.headers).kind == EventKind.OTHER


def test_paypal_suspended_subscription_is_paused_and_retry_is_capped():
    simulator, provider = get_simulator("paypal"), get_provider("paypal")
    simulator.fail_subscription(LOW_BALANCE, **USD, subscription_id="I-1", status="suspended")
    assert provider.fetch_subscription("I-1").status == SubscriptionStatus.PAUSED
    provider.retry_subscription("I-1", max_amount=1000, idempotency_key="k")
    assert simulator.requests[-1][2]["amount"] == {"currency_code": "USD", "value": "10.00"}


def test_paypal_link_is_not_emailed_by_paypal():
    simulator = get_simulator("paypal")
    link = get_provider("paypal").create_payment_link(
        **USD, description="d", expires_at=0, case_id="case_1", idempotency_key="k"
    )
    assert link.expires_at is None
    assert simulator.requests[-1][2]["send_to_recipient"] is False


# --- shared -----------------------------------------------------------------


@pytest.mark.parametrize("name", ["stripe", "paypal"])  # Razorpay sends no reason of its own for this
def test_stolen_card_never_gets_a_link(client, name):
    body = {"provider": name, "error_reason": "stolen_card", "method": "card"}
    case_id = client.post("/demo/events/replay", json=body).json()["data"]["case_id"]
    assert client.get(f"/cases/{case_id}").json()["data"]["status"] == "ESCALATED"
    assert get_simulator(name).links == {}


def test_errors_do_not_leak_keys():
    provider = get_provider("stripe")
    provider._http._transport = httpx.MockTransport(lambda _: httpx.Response(500, json={"error": "sk_live_secret"}))
    with pytest.raises(ProviderError) as error:
        provider.fetch_payment("pi_1")
    assert "sk_live" not in str(error.value)
