"""When a customer may be contacted, for links and messages alike."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.config import get_settings
from app.db.models import ActionRecord, CustomerContact, RecoveryCase, utcnow
from app.domain.timezones import customer_zones, quiet_until
from app.providers.registry import PROVIDER_NAMES, get_provider, get_simulator
from app.services import actions, contacts, maintenance
from tests.helpers import (
    EXPIRED,
    LOW_BALANCE,
    actions_of,
    deliver,
    failed_case,
    money,
    only_case,
    paid_case,
    subscription_case_with_link,
)

IST = ("Asia/Kolkata",)


@pytest.fixture
def policy(monkeypatch):
    """Change settings for one test."""

    def change(**values):
        for key, value in values.items():
            monkeypatch.setattr(get_settings(), key, value)

    return change


# --- quiet hours -------------------------------------------------------------


@pytest.mark.parametrize(
    ("utc", "zones", "expected"),
    [
        ("2026-06-01T12:00", IST, None),  # 17:30 in India
        ("2026-06-01T17:00", IST, "2026-06-02T02:30"),  # 22:30 -> 08:00 the next day
        ("2026-06-01T01:00", IST, "2026-06-01T02:30"),  # 06:30 -> 08:00 the same day
        # 07:00 in New York and 04:00 in Los Angeles: wait for the later morning.
        ("2026-06-01T11:00", ("America/New_York", "America/Los_Angeles"), "2026-06-01T15:00"),
        # Summer time: 08:00 in London is 07:00 UTC in June and 08:00 UTC in January.
        ("2026-06-01T03:00", ("Europe/London",), "2026-06-01T07:00"),
        ("2026-01-01T03:00", ("Europe/London",), "2026-01-01T08:00"),
    ],
)
def test_quiet_hours_follow_the_customer(utc, zones, expected):
    now = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)
    until = quiet_until(now, zones, "22:00", "08:00")
    assert (until and until.strftime("%Y-%m-%dT%H:%M")) == expected


def test_where_a_customer_is():
    assert customer_zones("+91 99999 99999", "USD", "UTC") == IST  # the phone says more than the currency
    assert customer_zones("+353 1 234", "EUR", "UTC") == ("Europe/Dublin",)
    assert customer_zones(None, "GBP", "UTC") == ("Europe/London",)
    assert customer_zones("0999", "XYZ", "UTC") == ("UTC",)


def _send_again(db, mail, case, **payload) -> None:
    """Back to the moment before the first message."""
    mail.status, mail.next_attempt_at, mail.payload = "pending", None, {"url": "https://x", **payload}
    case.contact_count = 0
    db.execute(delete(CustomerContact))
    db.commit()


def test_message_waits_for_the_morning(db_session, monkeypatch, policy):
    """The email waits for the morning and is then sent by itself."""
    night = datetime(2026, 6, 1, 17, 0, tzinfo=timezone.utc)
    case = failed_case(db_session, "razorpay", phone="+919999999999")
    [mail] = actions_of(db_session, "SEND_EMAIL_RECOVERY")
    case.created_at = night
    _send_again(db_session, mail, case)
    # Only now: the lines above run at the real time of day.
    policy(quiet_hours_start="22:00", quiet_hours_end="08:00")

    actions.run_action(db_session, mail.id, now=night)
    db_session.expire_all()
    assert (mail.status, mail.last_error, mail.attempts) == ("pending", "QUIET_HOURS", 1)
    assert actions.run_action(db_session, mail.id, now=night + timedelta(hours=1)) is False  # not due

    actions.run_action(db_session, mail.id, now=night + timedelta(hours=9, minutes=31))
    db_session.expire_all()
    assert mail.status == "simulated"
    assert only_case(db_session).contact_count == 1


def test_message_is_dropped_if_the_link_ends_first(db_session):
    failed_case(db_session, "stripe")
    case = failed_case(db_session, "stripe", email="other@example.com")
    mail = actions_of(db_session, "SEND_EMAIL_RECOVERY")[1]
    _send_again(db_session, mail, case, expires_at=int(utcnow().timestamp()) + 3600)
    contacts.reserve_contact(db_session, "other@example.com", "another action", utcnow())
    actions.run_action(db_session, mail.id)  # may go out in four hours, but the link ends in one
    db_session.expire_all()
    assert mail.status == "cancelled"


# --- limits per customer -----------------------------------------------------


def test_one_customer_with_many_failures_gets_few_messages(db_session, policy):
    policy(contact_cooldown_minutes=0)
    for number in range(5):
        failed_case(db_session, PROVIDER_NAMES[number % 3], email="Busy@Example.com" if number % 2 else "busy@example.com")
    sent = [a for a in actions_of(db_session, "SEND_EMAIL_RECOVERY") if a.status == "simulated"]
    waiting = [a for a in actions_of(db_session, "SEND_EMAIL_RECOVERY") if a.status == "pending"]
    assert len(sent) == get_settings().max_contacts_per_customer_24h == 3
    assert {a.last_error for a in waiting} <= {"CUSTOMER_CONTACT_LIMIT"}


def test_second_message_waits_for_the_cooldown(db_session):
    failed_case(db_session, "stripe")
    failed_case(db_session, "stripe")
    first, second = actions_of(db_session, "SEND_EMAIL_RECOVERY")
    assert (first.status, second.status, second.last_error) == ("simulated", "pending", "CONTACT_COOLDOWN")
    actions.run_due_actions(db_session, now=utcnow() + timedelta(minutes=241))
    db_session.expire_all()
    assert second.status == "simulated"


def test_message_is_not_sent_once_the_customer_paid(db_session):
    failed_case(db_session, "stripe")
    case = failed_case(db_session, "stripe")
    paid = get_simulator("stripe").pay_link(case.active_payment_link_id, **money("stripe"), case_id=case.id)
    deliver(db_session, "stripe", paid)
    actions.run_due_actions(db_session, now=utcnow() + timedelta(minutes=241))
    assert actions_of(db_session, "SEND_EMAIL_RECOVERY")[1].status == "cancelled"


# --- links -------------------------------------------------------------------


@pytest.mark.parametrize("name", PROVIDER_NAMES)
@pytest.mark.parametrize("how", ["stopped", "paid elsewhere"])
def test_link_is_cancelled_when_the_case_closes(client, db_session, name, how):
    simulator = get_simulator(name)
    case = failed_case(db_session, name, payment_id="PAYMENT1")
    link_id = case.active_payment_link_id
    if how == "stopped":
        assert client.post(f"/cases/{case.id}/stop", json={}).status_code == 200
    else:
        deliver(db_session, name, simulator.pay(**money(name), payment_id="PAYMENT1"))
    assert simulator.links[link_id]["status"].lower() in {"cancelled", "expired"}
    assert only_case(db_session).active_payment_link_id is None


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_paid_just_before_it_was_stopped(client, db_session, name):
    """The webhook is still on its way, so cancelling finds the payment."""
    case = failed_case(db_session, name)
    paid = get_simulator(name).pay_link(case.active_payment_link_id, **money(name), case_id=case.id)
    client.post(f"/cases/{case.id}/stop", json={})
    assert only_case(db_session).status == "RECOVERED"
    deliver(db_session, name, paid)  # and now the webhook
    assert client.get("/ledger").json()["meta"]["count"] == 1


# --- subscriptions -----------------------------------------------------------


@pytest.mark.parametrize("name", ["stripe", "paypal"])
def test_paid_link_settles_the_invoice_of_the_provider(db_session, name):
    """Otherwise the provider would charge the customer again."""
    simulator = get_simulator(name)
    case = subscription_case_with_link(db_session, name)
    deliver(db_session, name, simulator.pay_link(case.active_payment_link_id, **money(name), case_id=case.id))
    assert only_case(db_session).status == "RECOVERED"
    [settled] = actions_of(db_session, "SETTLE_SUBSCRIPTION")
    assert settled.status == "settled"
    subscription = get_provider(name).fetch_subscription("SUB1")
    assert subscription.last_charge_paid or not subscription.amount
    assert get_provider(name).retry_subscription("SUB1", max_amount=10**6, idempotency_key="x").status != "requested"


def test_no_link_while_razorpay_still_charges_by_itself(db_session):
    """Razorpay cannot be told that the invoice is paid, so a link now could
    make the customer pay twice."""
    simulator = get_simulator("razorpay")
    deliver(
        db_session, "razorpay", simulator.fail_subscription(EXPIRED, **money("razorpay"), subscription_id="SUB1")
    )
    case = only_case(db_session)
    assert (case.status, case.recommended_action) == ("ACTION_PROPOSED", "CREATE_PAYMENT_LINK")
    assert simulator.links == {}
    [resume] = actions_of(db_session, "RESUME_CASE")
    assert resume.status == "pending"

    deliver(db_session, "razorpay", simulator.stop_subscription("SUB1"))
    assert only_case(db_session).status == "PAYMENT_PENDING"
    assert len(simulator.links) == 1


def test_waiting_case_wakes_up_even_if_the_event_is_lost(db_session):
    simulator = get_simulator("razorpay")
    deliver(
        db_session, "razorpay", simulator.fail_subscription(EXPIRED, **money("razorpay"), subscription_id="SUB1")
    )
    simulator.stop_subscription("SUB1")  # never delivered
    actions.run_due_actions(db_session, now=utcnow() + timedelta(hours=25))
    actions.run_due_actions(db_session)
    assert only_case(db_session).status == "PAYMENT_PENDING"


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_retry_becomes_a_link_when_the_provider_gives_up(db_session, name):
    simulator = get_simulator(name)
    deliver(db_session, name, simulator.fail_subscription(LOW_BALANCE, **money(name), subscription_id="SUB1"))
    assert only_case(db_session).recommended_action == "RETRY_MANDATE"
    deliver(db_session, name, simulator.stop_subscription("SUB1"))
    case = only_case(db_session)
    assert (case.recommended_action, case.status) == ("CREATE_PAYMENT_LINK", "PAYMENT_PENDING")
    assert len(simulator.links) == 1


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_cancelled_subscription_ends_the_case_and_its_link(db_session, name):
    simulator = get_simulator(name)
    deliver(db_session, name, simulator.fail_subscription(LOW_BALANCE, **money(name), subscription_id="SUB1"))
    deliver(db_session, name, simulator.stop_subscription("SUB1", cancelled=True))
    assert only_case(db_session).status == "STOPPED"


def test_next_failed_month_opens_a_new_case(db_session):
    simulator = get_simulator("stripe")
    for _month in range(2):
        deliver(
            db_session,
            "stripe",
            simulator.fail_subscription(LOW_BALANCE, **money("stripe"), subscription_id="SUB1"),
        )
        deliver(db_session, "stripe", simulator.charge_subscription("SUB1", **money("stripe")))
    assert [c.status for c in db_session.scalars(select(RecoveryCase))] == ["MANDATE_RECOVERED"] * 2


# --- closing old cases ---------------------------------------------------------


def test_old_case_is_closed_with_its_link(db_session):
    case = failed_case(db_session, "stripe")
    link_id = case.active_payment_link_id
    case.created_at = utcnow() - timedelta(hours=73)
    db_session.commit()
    assert maintenance.close_stale_cases(db_session) == [case.id]
    assert only_case(db_session).status == "EXPIRED"
    assert get_simulator("stripe").links[link_id]["status"] == "expired"


def test_old_case_that_was_paid_is_not_closed(db_session):
    case = failed_case(db_session, "stripe")
    get_simulator("stripe").pay_link(case.active_payment_link_id, **money("stripe"), case_id=case.id)
    case.created_at = utcnow() - timedelta(hours=73)
    db_session.commit()
    assert maintenance.close_stale_cases(db_session) == []
    assert only_case(db_session).status == "RECOVERED"


def test_finished_work_is_not_queued_again(db_session):
    paid_case(db_session, "stripe")
    left = db_session.scalars(select(ActionRecord).where(ActionRecord.status.in_(["pending", "running", "failed"])))
    assert list(left) == []
