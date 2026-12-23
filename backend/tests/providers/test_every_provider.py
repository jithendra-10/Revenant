"""One suite, run against every provider adapter. It posts each provider's own
signed webhooks to /webhooks/{provider}, so nothing here is provider-specific.
"""
import dataclasses
import json
from datetime import timedelta

import pytest

from app.config import get_settings
from app.db.models import utcnow
from app.ingestion.events import process_due_events
from app.providers.registry import PROVIDER_NAMES, get_provider, get_simulator
from app.providers.simulated import SimulatedFailure, Webhook

OTP = SimulatedFailure("otp_not_completed")
LOW_BALANCE = SimulatedFailure("insufficient_balance")

EMAIL = "customer@example.com"


@pytest.fixture(params=PROVIDER_NAMES)
def name(request):
    return request.param


@pytest.fixture
def sim(name):
    return get_simulator(name)


@pytest.fixture
def small(sim):
    """An amount below the approval limit, in the provider's usual currency."""
    return {"amount": 4800, "currency": "USD"} if sim.default_currency == "USD" else {"amount": 480000, "currency": "INR"}


def send(client, name: str, webhook: Webhook, *, expect: int = 200) -> dict:
    response = client.post(f"/webhooks/{name}", content=webhook.body, headers=dict(webhook.headers))
    assert response.status_code == expect, response.text
    data = response.json().get("data") or response.json()["error"]
    if data.get("status") == "accepted":
        # The answer goes out before the work is done; the test client then
        # runs the background task before it returns.
        data["case_id"] = client.get(f"/events/{data['queue_id']}").json()["data"]["case_id"]
    return data


def case_of(client, case_id: str) -> dict:
    return client.get(f"/cases/{case_id}").json()["data"]


def all_cases(client) -> list[dict]:
    return client.get("/cases").json()["data"]


# --- webhooks ---------------------------------------------------------------


def test_changed_or_unsigned_webhook_is_refused(client, name, sim, small):
    webhook = sim.fail_payment(OTP, **small)
    changed = dataclasses.replace(webhook, body=webhook.body + b" ")  # still valid JSON

    assert send(client, name, changed, expect=400)["code"] == "INVALID_SIGNATURE"
    assert send(client, name, dataclasses.replace(webhook, headers={}), expect=400)["code"] == "INVALID_SIGNATURE"
    assert all_cases(client) == []


def test_webhook_signed_for_another_account_is_refused(client, name, sim, small):
    foreign = type(sim)("another-secret").fail_payment(OTP, **small)
    send(client, name, foreign, expect=400)


def test_same_event_twice_is_ignored(client, name, sim, small):
    webhook = sim.fail_payment(OTP, **small)
    assert send(client, name, webhook)["status"] == "accepted"
    assert send(client, name, webhook)["status"] == "duplicate_suppressed"
    assert len(all_cases(client)) == 1


def test_same_event_id_from_two_providers_is_not_a_duplicate(client):
    for provider in PROVIDER_NAMES:
        body = {"provider": provider, "event_id": "evt_same"}
        assert client.post("/demo/webhook/duplicate", json=body).json()["data"]["status"] == "ignored"


# --- Pipeline A -------------------------------------------------------------


def test_failed_payment_is_recovered_through_a_link(client, name, sim, small):
    case_id = send(client, name, sim.fail_payment(OTP, **small, email=EMAIL))["case_id"]

    case = case_of(client, case_id)
    assert (case["provider"], case["pipeline"], case["status"]) == (name, "PAYMENT_FAILURE", "PAYMENT_PENDING")
    assert case["currency"] == small["currency"]
    assert case["amount"] == small["amount"] / 100
    assert case["customer"]["masked_email"] == "c***@example.com"
    [link_id] = sim.links
    assert case["active_payment_link_id"] == link_id
    [link] = [a["link_url"] for a in case["actions"] if a["action_type"] == "CREATE_PAYMENT_LINK"]
    assert link.startswith("https://")

    paid = sim.pay_link(link_id, **small, case_id=case_id)
    assert send(client, name, paid)["case_id"] == case_id
    assert case_of(client, case_id)["status"] == "RECOVERED"
    [entry] = client.get("/ledger").json()["data"]
    assert (entry["provider"], entry["currency"], entry["recovered_amount"]) == (
        name,
        small["currency"],
        small["amount"] / 100,
    )

    # The provider's API agrees with its webhook.
    assert get_provider(name).fetch_payment(entry["payment_ref"]).amount == small["amount"]


def test_already_paid_payment_gets_no_link(client, name, sim, small):
    late = sim.fail_payment(OTP, **small, payment_id="PAYMENT1")
    sim.pay(**small, payment_id="PAYMENT1")
    case = case_of(client, send(client, name, late)["case_id"])
    assert case["status"] == "SUPPRESSED"
    assert sim.links == {}


def test_repeated_failure_of_one_payment_makes_one_case(client, name, sim, small):
    first = send(client, name, sim.fail_payment(OTP, **small, payment_id="PAYMENT1"))
    second = send(client, name, sim.fail_payment(OTP, **small, payment_id="PAYMENT1"))
    assert first["case_id"] == second["case_id"]
    assert len(sim.links) == 1


def test_large_amount_waits_for_a_person(client, approver, name, sim, small):
    large = {**small, "amount": small["amount"] * 4}
    case_id = send(client, name, sim.fail_payment(OTP, **large))["case_id"]
    assert case_of(client, case_id)["status"] == "APPROVAL_REQUIRED"
    assert sim.links == {}

    assert approver.post(f"/cases/{case_id}/approve", json={}).status_code == 200
    assert case_of(client, case_id)["status"] == "PAYMENT_PENDING"
    assert len(sim.links) == 1


def test_currency_without_a_rate_waits_for_a_person(client, name, sim):
    case_id = send(client, name, sim.fail_payment(OTP, amount=100, currency="SGD"))["case_id"]
    case = case_of(client, case_id)
    assert case["status"] == "APPROVAL_REQUIRED"
    assert case["amount_inr"] is None
    assert client.get("/metrics/summary").json()["data"]["cases_without_inr_rate"] == 1


def test_missed_webhook_is_found_by_recheck(client, name, sim, small):
    case_id = send(client, name, sim.fail_payment(OTP, **small, payment_id="PAYMENT1"))["case_id"]
    sim.pay(**small, payment_id="PAYMENT1")  # its webhook never arrives
    client.post(f"/cases/{case_id}/recheck")
    assert case_of(client, case_id)["status"] == "RECOVERED"


# --- Pipeline B -------------------------------------------------------------


def _order(client, name, small) -> str:
    response = client.post("/demo/orders/create", json={"provider": name, **small})
    return response.json()["data"]["order_id"]


def _scan(client) -> list[str]:
    return client.post("/demo/scanner/run", json={}).json()["data"]["cases_created"]


def test_abandoned_order_is_recovered(client, name, sim, small):
    order_id = _order(client, name, small)
    [case_id] = _scan(client)
    case = case_of(client, case_id)
    assert (case["provider"], case["pipeline"], case["status"]) == (name, "CHECKOUT_ABANDONMENT", "PAYMENT_PENDING")

    # The customer goes back and pays the first order, not our link.
    assert send(client, name, sim.pay(**small, order_id=order_id))["case_id"] == case_id
    assert case_of(client, case_id)["status"] == "RECOVERED"


def test_paid_order_is_not_abandoned(client, name, sim, small):
    sim.pay(**small, order_id=_order(client, name, small))
    assert _scan(client) == []


def test_order_with_a_failed_payment_belongs_to_pipeline_a(client, name, sim, small):
    order_id = _order(client, name, small)
    sim.fail_payment(OTP, **small, order_id=order_id)  # its webhook never arrives
    assert _scan(client) == []
    [case] = all_cases(client)
    assert (case["pipeline"], case["reference_ids"]["order_id"]) == ("PAYMENT_FAILURE", order_id)


# --- Pipeline C -------------------------------------------------------------


def test_failed_subscription_charge_is_retried(client, name, sim, small):
    case_id = send(client, name, sim.fail_subscription(LOW_BALANCE, **small, subscription_id="SUB1"))["case_id"]
    case = case_of(client, case_id)
    assert (case["recommended_action"], case["status"]) == ("RETRY_MANDATE", "PAYMENT_PENDING")

    # The provider fails again by itself: still one case.
    assert send(client, name, sim.fail_subscription(LOW_BALANCE, **small, subscription_id="SUB1"))["case_id"] == case_id

    send(client, name, sim.charge_subscription("SUB1", **small))
    assert case_of(client, case_id)["status"] == "MANDATE_RECOVERED"
    assert len(client.get("/ledger").json()["data"]) == 1


def test_cancelled_subscription_is_left_alone(client, name, sim, small):
    failed = sim.fail_subscription(LOW_BALANCE, **small, status="cancelled")
    assert case_of(client, send(client, name, failed)["case_id"])["status"] == "SUPPRESSED"


def test_payment_event_of_a_subscription_charge_is_ignored(client, name, sim, small):
    """Razorpay and Stripe also send a payment event for the same failure."""
    charge = send(client, name, sim.fail_subscription(LOW_BALANCE, **small))
    for payment_id in sim.payments:
        assert get_provider(name).is_subscription_charge(payment_id)
    assert [c["id"] for c in all_cases(client)] == [charge["case_id"]]


# --- demo endpoints, console data -------------------------------------------


def test_demo_payment_works_on_every_case(client, name, sim):
    fail = client.post("/demo/events/replay", json={"provider": name}).json()["data"]["case_id"]
    client.post("/demo/orders/create", json={"provider": name})
    [abandoned] = _scan(client)
    mandate = client.post("/demo/mandates/fail", json={"provider": name}).json()["data"]["case_id"]

    for case_id in (fail, abandoned, mandate):
        status = case_of(client, case_id)["status"]
        assert status == "PAYMENT_PENDING", (case_id, status)
        client.post(f"/demo/cases/{case_id}/pay")
        assert case_of(client, case_id)["status"] in {"RECOVERED", "MANDATE_RECOVERED"}


def test_provider_outage_loses_no_event(client, name, sim, small, monkeypatch, db_session):
    webhook = sim.fail_payment(OTP, **small)
    with monkeypatch.context() as outage:
        outage.setattr(type(sim), "_answer", lambda *_: (503, {}))
        response = client.post(f"/webhooks/{name}", content=webhook.body, headers=dict(webhook.headers))
        # PayPal itself has to check the signature, so there the sender must try again.
        assert response.status_code == (502 if name == "paypal" else 200)
    assert all_cases(client) == []

    if name == "paypal":
        send(client, name, webhook)
    process_due_events(db_session, now=utcnow() + timedelta(hours=1))
    [case] = all_cases(client)
    assert case["status"] == "PAYMENT_PENDING"
    assert len(sim.links) == 1


def test_provider_without_keys_is_not_available(client, name, monkeypatch):
    no_keys = {"razorpay_key_id": "", "stripe_secret_key": "", "paypal_client_id": ""}
    live = get_settings().model_copy(update={"demo_mode": False, **no_keys})
    monkeypatch.setattr("app.providers.registry.get_settings", lambda: live)
    assert client.post(f"/webhooks/{name}", content=b"{}").status_code == 404
    assert client.post("/demo/events/replay", json={"provider": name}).status_code == 404


def test_unknown_provider_is_404(client):
    assert client.post("/webhooks/nobody", content=b"{}").status_code == 404


def test_pipelines_never_name_a_provider():
    """The point of the adapters: pipelines and services work for any of them."""
    from pathlib import Path

    app = Path(__file__).resolve().parents[2] / "app"
    for folder in ("pipelines", "ingestion"):
        for path in (app / folder).glob("*.py"):
            code = path.read_text(encoding="utf-8").lower()
            for provider in PROVIDER_NAMES:
                assert f'"{provider}"' not in code, path


def test_events_that_mean_nothing_to_us_are_stored_and_ignored(client):
    sim = get_simulator("stripe")
    assert send(client, "stripe", sim._event("customer.created", {"id": "cus_1"}))["status"] == "ignored"
    assert json.dumps(all_cases(client)) == "[]"
