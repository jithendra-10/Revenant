"""Stop or repeat the work at every step: nothing may happen twice or get lost."""
import threading
from datetime import timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm.exc import StaleDataError

from app.db.models import CustomerContact, LedgerTransaction, RecoveryCase, RecoveryLedger, utcnow
from app.db.session import SessionLocal
from app.domain.enums import CaseStatus
from app.ingestion.events import process_due_events, process_event
from app.providers.registry import PROVIDER_NAMES, get_simulator
from app.services import actions, email
from app.services.work_queue import LOCK_SECONDS
from tests.helpers import (
    EMAIL,
    OTP,
    actions_of,
    assert_balanced,
    count,
    deliver,
    failed_case,
    money,
    only_case,
    store,
    subscription_case_with_link,
)


class Killed(BaseException):
    """Not an Exception, so no handler can tidy up: like a killed process."""


def finish_everything(minutes: int = 0) -> None:
    """What the worker does later, in a new process."""
    for step in range(12):
        now = utcnow() + timedelta(seconds=(LOCK_SECONDS + 1) * (step + 1), minutes=minutes)
        with SessionLocal() as db:
            process_due_events(db, now=now)
            actions.run_due_actions(db, now=now)


def _run_and_die_at_commit(work, number: int, *, after: bool) -> bool:
    """Run `work` and kill it right before or after its n-th commit. False if
    it finished before that."""
    commits = 0

    def on_commit(_session):
        nonlocal commits
        commits += 1
        if commits == number:
            raise Killed

    db = SessionLocal()
    moment = "after_commit" if after else "before_commit"
    event.listen(db, moment, on_commit)
    try:
        work(db)
        return False
    except Killed:
        return True
    finally:
        event.remove(db, moment, on_commit)
        db.close()


@pytest.fixture
def sent_emails(monkeypatch):
    """The email service: it remembers keys, like the real one."""
    sent = {}

    def send(case, *, idempotency_key, **_):
        sent.setdefault(idempotency_key, []).append(case.customer_email)
        return {"status": "sent", "subject": "Hello", "email_id": idempotency_key}

    monkeypatch.setattr(email, "send_recovery_email", send)
    return sent


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_killed_at_every_commit_of_a_failed_payment(name, after, sent_emails, _fresh_state):
    from app.db.session import Base, engine
    from app.providers import registry

    for number in range(1, 40):
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)
        registry.reset()
        sent_emails.clear()
        simulator = get_simulator(name)
        webhook = simulator.fail_payment(OTP, **money(name), email=EMAIL)
        with SessionLocal() as db:
            stored_id = store(db, name, webhook)

        killed = _run_and_die_at_commit(lambda db: process_event(db, stored_id), number, after=after)
        finish_everything()

        with SessionLocal() as db:
            case = only_case(db)
            assert case.status == CaseStatus.PAYMENT_PENDING.value, (number, case.status)
            assert (case.attempt_count, case.contact_count) == (1, 1), number
            assert list(simulator.links) == [case.active_payment_link_id], number
            assert len(sent_emails) == 1, number  # one key: the service sends it once
            assert count(db, CustomerContact) == 1, number
        if not killed:
            assert number > 3
            return
    raise AssertionError("never finished")


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_killed_at_every_commit_of_a_payment(name, after, db_session):
    simulator = get_simulator(name)
    for number in range(1, 40):
        case = failed_case(db_session, name, email=f"c{number}@example.com")
        case_id, link_id = case.id, case.active_payment_link_id
        paid = simulator.pay_link(link_id, **money(name), case_id=case_id)
        stored_id = store(db_session, name, paid)

        killed = _run_and_die_at_commit(lambda db: process_event(db, stored_id), number, after=after)
        finish_everything()

        db_session.expire_all()
        assert db_session.get(RecoveryCase, case_id).status == CaseStatus.RECOVERED.value
        for table in (RecoveryLedger, LedgerTransaction):
            entries = list(db_session.scalars(select(table).where(table.case_id == case_id)))
            assert len(entries) == 1, (number, table)
        assert_balanced(db_session)
        if not killed:
            return
    raise AssertionError("never finished")


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_link_answer_lost_on_the_way_back(name, db_session, monkeypatch):
    """The provider made the link, but we never heard: the next try must find it."""
    from app.providers.registry import get_provider

    provider = get_provider(name)
    create, calls = provider.create_payment_link, []

    def lose_first_answer(**fields):
        link = create(**fields)
        calls.append(link.id)
        if len(calls) == 1:
            raise TimeoutError("no answer")
        return link

    monkeypatch.setattr(provider, "create_payment_link", lose_first_answer)
    failed_case(db_session, name)
    finish_everything()

    assert len(calls) == 2 and calls[0] == calls[1]
    assert list(get_simulator(name).links) == [calls[0]]
    assert only_case(db_session).active_payment_link_id == calls[0]


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_link_that_cannot_be_made_goes_to_a_person(name, db_session, monkeypatch):
    from app.providers.registry import get_provider

    def refuse(**_):
        raise RuntimeError("refused")

    monkeypatch.setattr(get_provider(name), "create_payment_link", refuse)
    failed_case(db_session, name)
    for hours in range(1, 12):
        actions.run_due_actions(db_session, now=utcnow() + timedelta(hours=hours * 1.5))
    [action] = actions_of(db_session, "CREATE_PAYMENT_LINK")
    assert (action.status, action.attempts, action.last_error) == ("failed", 8, "refused")
    assert only_case(db_session).status == "ESCALATED"


def test_email_with_unknown_result_is_not_sent_a_day_later(db_session, monkeypatch):
    """After 24 hours the email service has forgotten the key, so another try
    could reach the customer a second time."""
    calls = []

    def no_answer(*_, **__):
        calls.append(1)
        raise TimeoutError("no answer")

    monkeypatch.setattr(email, "send_recovery_email", no_answer)
    failed_case(db_session, "stripe")
    assert len(calls) == 1
    monkeypatch.setattr("app.services.safety_gate.evaluate", _always_allowed)
    actions.run_due_actions(db_session, now=utcnow() + timedelta(hours=30))
    [action] = actions_of(db_session, "SEND_EMAIL_RECOVERY")
    assert action.status in {"failed", "cancelled"}
    assert len(calls) == 1


def _always_allowed(*_, **__):
    from app.services.safety_gate import SafetyGateResult

    return SafetyGateResult(allowed=True, checks={})


def _at_the_same_time(*jobs) -> list:
    barrier, results = threading.Barrier(len(jobs)), [None] * len(jobs)

    def run(index, job):
        with SessionLocal() as db:
            barrier.wait()
            try:
                results[index] = job(db)
            except Exception as exc:  # noqa: BLE001 - the test looks at it
                results[index] = exc

    threads = [threading.Thread(target=run, args=item) for item in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_many_workers_on_one_event(name, db_session):
    stored_id = store(db_session, name, get_simulator(name).fail_payment(OTP, **money(name), email=EMAIL))
    results = _at_the_same_time(*[lambda db: process_event(db, stored_id)] * 5)
    assert results.count(True) == 1
    finish_everything()
    assert only_case(db_session).attempt_count == 1
    assert len(get_simulator(name).links) == 1


def test_two_failures_of_one_order_at_the_same_moment(db_session):
    """Two different events. Only the database can stop a second case."""
    simulator = get_simulator("razorpay")
    ids = [
        store(db_session, "razorpay", simulator.fail_payment(OTP, **money("razorpay"), order_id="order_1", email=EMAIL))
        for _ in range(4)
    ]
    _at_the_same_time(*[lambda db, i=i: process_event(db, i) for i in ids])
    finish_everything()
    assert only_case(db_session).attempt_count == 1
    assert len(simulator.links) == 1


def test_the_database_refuses_a_second_case_for_one_order(db_session):
    from sqlalchemy.exc import IntegrityError

    from app.pipelines.base import open_case

    fields = {"pipeline": "PAYMENT_FAILURE", "provider": "stripe", "amount": 100, "currency": "USD"}
    open_case(db_session, dedupe_key="stripe:order:1", **fields)
    with pytest.raises(IntegrityError):
        open_case(db_session, dedupe_key="stripe:order:1", **fields)


def test_two_people_cannot_change_one_case_at_once(db_session):
    case = failed_case(db_session, "stripe")
    with SessionLocal() as first, SessionLocal() as second:
        ours, theirs = first.get(RecoveryCase, case.id), second.get(RecoveryCase, case.id)
        ours.opt_out = True
        first.commit()
        theirs.contact_count = 0
        with pytest.raises(StaleDataError):
            second.commit()


def test_approve_twice_at_once_makes_one_link(client, approver):
    large = {"provider": "stripe", "amount": 50000}
    case_id = client.post("/demo/events/replay", json=large).json()["data"]["case_id"]
    codes = _at_the_same_time(
        *[lambda _db: approver.post(f"/cases/{case_id}/approve", json={}).status_code] * 4
    )
    assert codes.count(200) == 1 and set(codes) <= {200, 409}
    assert len(get_simulator("stripe").links) + len(get_simulator("stripe").orders) >= 1
    links = [a for a in client.get(f"/cases/{case_id}").json()["data"]["actions"] if "LINK" in a["action_type"]]
    assert len(links) == 1


@pytest.mark.parametrize("name", PROVIDER_NAMES)
def test_paid_while_the_link_was_being_made(name, db_session, monkeypatch):
    """The customer pays the first order while we wait for the provider. The
    new link must be closed again, and nothing sent."""
    from app.providers.registry import get_provider

    provider, simulator = get_provider(name), get_simulator(name)
    create = provider.create_payment_link

    def pay_meanwhile(**fields):
        with SessionLocal() as other:
            deliver(other, name, simulator.pay(**money(name), payment_id="PAYMENT1"))
        return create(**fields)

    monkeypatch.setattr(provider, "create_payment_link", pay_meanwhile)
    failed_case(db_session, name, payment_id="PAYMENT1")

    case = only_case(db_session)
    assert (case.status, case.contact_count, case.active_payment_link_id) == ("RECOVERED", 0, None)
    [cancel] = actions_of(db_session, "CANCEL_PAYMENT_LINK")
    assert cancel.result and cancel.status == "cancelled"
    assert actions_of(db_session, "SEND_EMAIL_RECOVERY") == []


@pytest.mark.parametrize("name", ["stripe", "paypal"])
def test_killed_at_every_commit_of_a_subscription_paid_by_link(name, db_session):
    simulator = get_simulator(name)
    for number in range(1, 40):
        case = subscription_case_with_link(db_session, name, f"SUB{number}", email=f"s{number}@example.com")
        paid = simulator.pay_link(case.active_payment_link_id, **money(name), case_id=case.id)
        stored_id = store(db_session, name, paid)
        killed = _run_and_die_at_commit(lambda db: process_event(db, stored_id), number, after=True)
        finish_everything()
        settled = actions_of(db_session, "SETTLE_SUBSCRIPTION")[-1]
        assert settled.case_id == case.id
        assert settled.status in {"settled", "already_settled"}
        if not killed:
            return
    raise AssertionError("never finished")
