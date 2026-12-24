"""The fraud risk check: the rules, what the safety gate does with them, and
what happens to links that were sent before an attack became visible."""
from dataclasses import replace

import pytest
from sqlalchemy import select

from app.crypto import email_key
from app.db.models import ActionRecord, AuditLog, PaymentAttempt, RecoveryCase
from app.ingestion.events import process_event, receive_event
from app.providers.registry import get_provider, get_simulator
from app.providers.simulated import SimulatedFailure
from tests.helpers import EMAIL, OTP, count, deliver, money, paid_case

PROVIDERS = ["razorpay", "stripe", "paypal"]
WITH_CARDS = ["razorpay", "stripe"]  # PayPal does not say which card was used
START = 1_760_000_000


# OTP failures normally get a link, so they are the hard case for these tests.
def fail(db, name, failure=OTP, *, at=None, **fields) -> RecoveryCase:
    """One failed payment, optionally at a given second."""
    webhook = get_simulator(name).fail_payment(failure, **{**money(name), "method": "card", **fields})
    provider = get_provider(name)
    event = provider.parse_event(webhook.body, webhook.headers)
    if at is not None:
        event = replace(event, occurred_at=START + at)
    stored, _ = receive_event(db, event, payload={})
    process_event(db, stored.id)
    db.expire_all()
    db.refresh(stored)
    assert stored.status == "done", stored.last_error
    return db.get(RecoveryCase, stored.case_id)


def codes(case) -> set[str]:
    return {reason["code"] for reason in case.fraud_reasons}


def all_cases(db) -> list[RecoveryCase]:
    db.expire_all()
    return list(db.scalars(select(RecoveryCase).order_by(RecoveryCase.created_at)))


def open_links(name) -> list[dict]:
    """The links a customer could still pay."""
    return [x for x in get_simulator(name).links.values() if x["status"] in {"created", "open", "UNPAID"}]


@pytest.mark.parametrize("name", PROVIDERS)
def test_a_normal_failure_still_gets_its_link(db_session, name):
    case = fail(db_session, name, OTP, email=EMAIL, card="a")
    assert (case.status, case.fraud_level, case.fraud_reasons) == ("PAYMENT_PENDING", "LOW", [])
    assert len(open_links(name)) == 1


@pytest.mark.parametrize("name", PROVIDERS)
def test_card_testing_is_blocked_and_earlier_links_are_withdrawn(db_session, name):
    for i in range(12):
        fail(db_session, name, email=EMAIL, card=f"stolen-{i}", at=i * 20)
    cases = all_cases(db_session)
    assert len(cases) == 12
    assert {c.status for c in cases} == {"ESCALATED"}
    assert {c.fraud_level for c in cases} == {"HIGH"}
    assert open_links(name) == []
    assert get_simulator(name).links  # the first ones did get a link


@pytest.mark.parametrize("name", WITH_CARDS)
def test_one_card_with_many_customers(db_session, name):
    levels = [fail(db_session, name, email=f"c{i}@example.com", card="same", at=i * 60).fraud_level for i in range(5)]
    assert levels == ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH"]
    assert open_links(name) == []


@pytest.mark.parametrize("name", WITH_CARDS)
def test_third_card_needs_a_person_and_the_fifth_is_blocked(db_session, name):
    cases = [fail(db_session, name, email=EMAIL, card=f"card-{i}", at=i * 3600 * 2) for i in range(5)]
    db_session.expire_all()
    assert [c.fraud_level for c in cases[:4]] != ["LOW"] * 4
    assert cases[-1].fraud_level == "HIGH"
    assert codes(cases[-1]) == {"MANY_CARDS"}


def test_a_person_can_approve_medium_risk(client, approver, db_session):
    for i in range(3):
        case = fail(db_session, "stripe", email=EMAIL, card=f"card-{i}", at=i)
    assert (case.status, case.fraud_level) == ("APPROVAL_REQUIRED", "MEDIUM")
    receipt = client.get(f"/cases/{case.id}").json()["data"]["receipt"]
    assert receipt["policy_checks"][-1]["id"] == "FRAUD_REVIEW_REQUIRED"
    assert receipt["policy_checks"][-1]["status"] == "WARNING"
    assert "3 different cards" in receipt["policy_checks"][-1]["reason"]

    approver.post(f"/approvals/{case.id}/approve", json={"note": "I called the customer"})
    db_session.expire_all()
    assert case.status == "PAYMENT_PENDING" and case.active_payment_link_id


def test_nobody_can_approve_high_risk(client, approver, db_session):
    for i in range(3):
        waiting = fail(db_session, "stripe", email=EMAIL, card=f"card-{i}", at=i)
    assert waiting.status == "APPROVAL_REQUIRED"
    for i in range(3, 6):
        fail(db_session, "stripe", email=EMAIL, card=f"card-{i}", at=i)
    db_session.expire_all()
    assert waiting.status == "ESCALATED"
    assert approver.post(f"/approvals/{waiting.id}/approve", json={}).status_code == 409
    assert client.post(f"/cases/{waiting.id}/execute").status_code == 409


@pytest.mark.parametrize("name", ["stripe", "paypal"])
def test_a_reported_stolen_card_is_blocked_at_once(db_session, name):
    case = fail(db_session, name, SimulatedFailure("stolen_card"), email=EMAIL)
    assert (case.status, case.fraud_level) == ("ESCALATED", "HIGH")
    assert codes(case) == {"REPORTED_CARD"}
    assert not get_simulator(name).links


def test_razorpay_risk_refusal_needs_a_person(db_session):
    case = fail(db_session, "razorpay", SimulatedFailure("payment_risk_check_failed"), email=EMAIL)
    assert case.fraud_level == "MEDIUM" and codes(case) == {"SUSPECTED_CARD"}
    assert not get_simulator("razorpay").links


def test_failures_far_apart_are_normal(db_session):
    for i in range(12):
        case = fail(db_session, "razorpay", OTP, email=EMAIL, card="own", at=i * 20 * 60)
    assert case.fraud_level == "LOW"


def test_cases_a_person_already_has_show_the_risk_too(db_session):
    for i in range(6):  # a plain bank refusal goes to a person, without a link
        fail(db_session, "stripe", SimulatedFailure("bank_declined"), email=EMAIL, card=f"card-{i}", at=i)
    assert {(c.status, c.fraud_level) for c in all_cases(db_session)} == {("ESCALATED", "HIGH")}


def test_an_outage_is_not_blamed_on_the_customer(db_session):
    outage = SimulatedFailure("gateway_error", "GATEWAY_ERROR", "gateway")
    for i in range(12):
        case = fail(db_session, "razorpay", outage, email=EMAIL, card="own", at=i)
    assert case.fraud_level == "LOW"


def test_events_that_arrive_late_are_judged_by_when_they_happened(db_session):
    # All processed in the same second, as after an outage of our own.
    for i in range(12):
        case = fail(db_session, "razorpay", OTP, email=EMAIL, card="own", at=i * 5 * 3600)
    assert case.fraud_level == "LOW"
    for i in range(12):
        case = fail(db_session, "razorpay", OTP, email="b@example.com", card="b", at=i * 30)
    assert case.fraud_level == "HIGH"


def test_many_strangers_failing_with_one_amount(db_session):
    small = {"amount": 9900, "currency": "INR"}
    cases = [
        fail(db_session, "razorpay", email=f"x{i}@example.com", card=f"x{i}", at=i * 10, **small) for i in range(12)
    ]
    db_session.expire_all()
    assert cases[0].fraud_level == "LOW"
    assert cases[-1].fraud_level == "MEDIUM" and codes(cases[-1]) == {"SAME_AMOUNT_BURST"}


def test_a_popular_price_is_not_a_burst(db_session):
    small = {"amount": 9900, "currency": "INR"}
    for i in range(24):
        deliver(db_session, "razorpay", get_simulator("razorpay").pay(**small, email=f"p{i}@example.com"))
    for i in range(12):
        case = fail(db_session, "razorpay", email=f"x{i}@example.com", card=f"x{i}", **small)
    assert case.fraud_level == "LOW"


def test_an_amount_far_above_the_usual(db_session):
    for _ in range(3):
        deliver(db_session, "stripe", get_simulator("stripe").pay(amount=500, currency="USD", email=EMAIL))
    usual = fail(db_session, "stripe", OTP, email=EMAIL, amount=2000)
    assert usual.fraud_level == "LOW"
    unusual = fail(db_session, "stripe", OTP, email=EMAIL, amount=4000)
    assert codes(unusual) == {"UNUSUAL_AMOUNT"} and unusual.fraud_level == "MEDIUM"


def test_customers_without_an_email_are_not_one_customer(db_session):
    for i in range(12):
        case = fail(db_session, "razorpay", OTP, email="void@razorpay.com", card=f"v{i}", at=i * 90)
    assert case.fraud_level == "LOW"


@pytest.mark.parametrize("name", PROVIDERS)
def test_a_repeated_event_counts_once(db_session, name):
    webhook = get_simulator(name).fail_payment(OTP, **money(name), email=EMAIL, card="a")
    for _ in range(6):
        deliver(db_session, name, webhook)
    assert count(db_session, PaymentAttempt) == 1
    [case] = all_cases(db_session)
    assert case.fraud_level == "LOW"


def test_one_paid_payment_is_one_attempt(db_session):
    case = paid_case(db_session, "stripe")
    intent = get_simulator("stripe").payments[case.payment_id]
    deliver(db_session, "stripe", get_simulator("stripe")._event("payment_intent.succeeded", intent))
    captured = list(db_session.scalars(select(PaymentAttempt).where(PaymentAttempt.captured.is_(True))))
    assert len(captured) == 1 and captured[0].email_key == email_key(EMAIL)


def test_no_card_or_upi_id_is_stored_readably(db_session):
    fail(db_session, "razorpay", OTP, email=EMAIL, method="upi", card="asha")
    attempt = db_session.scalar(select(PaymentAttempt))
    assert attempt.instrument_key and "asha" not in attempt.instrument_key


def test_no_message_is_sent_for_a_blocked_case(db_session):
    for i in range(6):
        fail(db_session, "stripe", email=EMAIL, card=f"card-{i}", at=i)
    blocked = {c.id for c in all_cases(db_session)[2:]}
    sent = db_session.scalars(select(ActionRecord).where(ActionRecord.action_type == "SEND_EMAIL_RECOVERY"))
    assert not blocked & {a.case_id for a in sent}
    found = db_session.scalars(select(AuditLog).where(AuditLog.event_type == "FRAUD_RISK_FOUND"))
    assert all(EMAIL not in str(entry.event_metadata) for entry in found)


@pytest.mark.parametrize("name", PROVIDERS)
def test_the_demo_attack(client, name):
    answer = client.post("/demo/fraud/card_testing", json={"provider": name}).json()["data"]
    case = client.get(f"/cases/{answer['case_id']}").json()["data"]
    assert (case["status"], case["fraud_level"]) == ("ESCALATED", "HIGH")
    assert case["fraud_reasons"][0]["detail"]
    assert open_links(name) == []
