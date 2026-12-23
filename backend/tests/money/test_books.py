"""Refunds, disputes and reconciliation. The books must always balance."""
import random

import pytest
from sqlalchemy import delete, select

from app.db.models import Dispute, LedgerLine, LedgerTransaction, RecoveryCase
from app.providers.base import DisputeState
from app.providers.registry import PROVIDER_NAMES, get_simulator
from app.services import books, reconciliation
from tests.helpers import (
    EMAIL,
    LOW_BALANCE,
    actions_of,
    assert_balanced,
    deliver,
    failed_case,
    money,
    only_case,
    paid_case,
    store,
)

OPEN, WON, LOST, INQUIRY = DisputeState.OPEN, DisputeState.WON, DisputeState.LOST, DisputeState.INQUIRY


@pytest.fixture(params=PROVIDER_NAMES)
def name(request):
    return request.param


def totals(db, case) -> books.Totals:
    db.expire_all()
    return books.totals_by_case(db)[case.id]


def refund(db, name, case, amount) -> str:
    webhook = get_simulator(name).refund(case.payment_id, amount=amount, currency=case.currency)
    deliver(db, name, webhook)
    return next(reversed(get_simulator(name).refunds))


def dispute(db, name, case, state, *, amount=None, dispute_id="D1") -> None:
    webhook = get_simulator(name).dispute(
        case.payment_id, state, amount=amount or case.amount, currency=case.currency, dispute_id=dispute_id
    )
    deliver(db, name, webhook)


def issues(db) -> list[str]:
    return sorted(i["kind"] for i in reconciliation.run(db).issues)


# --- refunds -----------------------------------------------------------------


def test_partial_and_full_refund(client, db_session, name):
    case = paid_case(db_session, name)
    refund(db_session, name, case, 1000)
    t = totals(db_session, case)
    assert (t.recovered, t.refunded, t.net) == (case.amount, 1000, case.amount - 1000)
    assert client.get("/ledger").json()["data"][0]["money_state"] == "PARTLY_REFUNDED"
    assert client.get("/metrics/summary").json()["data"]["recovered_cases"] == 1

    refund(db_session, name, case, case.amount - 1000)
    assert totals(db_session, case).net == 0
    [row] = client.get("/ledger").json()["data"]
    assert (row["money_state"], row["net_amount"]) == ("REFUNDED", 0)
    summary = client.get("/metrics/summary").json()["data"]
    assert (summary["recovered_cases"], summary["net_recovered_amount"]) == (0, 0)
    assert only_case(db_session).status == "RECOVERED"  # what happened stays on record
    assert_balanced(db_session)


def test_the_same_refund_counts_once(db_session, name):
    case = paid_case(db_session, name)
    webhook = get_simulator(name).refund(case.payment_id, amount=1000, currency=case.currency)
    deliver(db_session, name, webhook)
    deliver(db_session, name, webhook)
    assert totals(db_session, case).refunded == 1000


def test_failed_refund_puts_the_money_back(db_session, name):
    case = paid_case(db_session, name)
    refund_id = refund(db_session, name, case, 1000)
    deliver(db_session, name, get_simulator(name).fail_refund(refund_id))
    t = totals(db_session, case)
    assert (t.refunded, t.net) == (0, case.amount)
    assert_balanced(db_session)


def test_refund_that_arrives_before_its_payment(db_session, name):
    from datetime import timedelta

    from app.db.models import EventStore, utcnow
    from app.ingestion.events import process_due_events

    case = failed_case(db_session, name, payment_id="PAYMENT1")
    simulator = get_simulator(name)
    paid = simulator.pay(**money(name), payment_id="PAYMENT1")
    early = deliver(
        db_session, name, simulator.refund("PAYMENT1", amount=1000, currency=money(name)["currency"])
    )
    assert db_session.get(EventStore, early, populate_existing=True).status == "pending"  # waits
    deliver(db_session, name, paid)
    process_due_events(db_session, now=utcnow() + timedelta(minutes=5))
    assert totals(db_session, case).refunded == 1000


def test_refund_of_a_payment_we_did_not_recover_is_ignored(client, db_session, name):
    simulator = get_simulator(name)
    simulator.pay(**money(name), payment_id="OTHER1")
    deliver(db_session, name, simulator.refund("OTHER1", amount=1000, currency=money(name)["currency"]))
    assert client.get("/queue").json()["data"] == []
    assert books.account_balances(db_session) == []


# --- disputes ----------------------------------------------------------------


def test_lost_dispute_reverses_the_recovery(client, db_session, name):
    case = paid_case(db_session, name)
    dispute(db_session, name, case, OPEN)
    t = totals(db_session, case)
    assert (t.held, t.net) == (case.amount, 0)
    dispute(db_session, name, case, LOST)
    t = totals(db_session, case)
    assert (t.held, t.lost, t.net) == (0, case.amount, 0)
    assert client.get("/ledger").json()["data"][0]["money_state"] == "CHARGED_BACK"
    assert_balanced(db_session)


def test_won_dispute_returns_the_money(db_session, name):
    case = paid_case(db_session, name)
    dispute(db_session, name, case, OPEN)
    dispute(db_session, name, case, WON)
    t = totals(db_session, case)
    assert (t.held, t.lost, t.net) == (0, 0, case.amount)
    assert db_session.scalar(select(Dispute)).state == "WON"
    assert_balanced(db_session)


def test_inquiry_moves_no_money(db_session, name):
    case = paid_case(db_session, name)
    dispute(db_session, name, case, INQUIRY)
    assert totals(db_session, case).net == case.amount
    dispute(db_session, name, case, OPEN)
    assert totals(db_session, case).net == 0


def test_late_opening_event_does_not_reopen_a_lost_dispute(db_session, name):
    case = paid_case(db_session, name)
    dispute(db_session, name, case, LOST)  # arrives first
    dispute(db_session, name, case, OPEN)
    t = totals(db_session, case)
    assert (t.held, t.lost) == (0, case.amount)


def test_money_can_only_leave_once(db_session, name):
    """Refunded and disputed: the provider never takes more than was paid."""
    case = paid_case(db_session, name)
    refund(db_session, name, case, case.amount - 1000)
    dispute(db_session, name, case, OPEN)
    t = totals(db_session, case)
    assert (t.refunded, t.held, t.net) == (case.amount - 1000, 1000, 0)
    assert_balanced(db_session)


def test_dispute_pauses_the_other_cases_of_that_customer(client, db_session, name):
    paid = paid_case(db_session, name)
    other = failed_case(db_session, name)
    stranger = failed_case(db_session, name, email="somebody@example.com")
    link_id = other.active_payment_link_id
    assert link_id

    dispute(db_session, name, paid, OPEN)
    from app.services import actions

    actions.run_due_actions(db_session)
    db_session.expire_all()
    assert (other.status, other.dispute_flag, other.active_payment_link_id) == ("ACTION_PROPOSED", True, None)
    assert get_simulator(name).links[link_id]["status"].lower() in {"cancelled", "expired"}
    assert (stranger.status, stranger.dispute_flag) == ("PAYMENT_PENDING", False)
    result = client.post(f"/cases/{other.id}/execute").json()["data"]["execution"]
    assert result == {"status": "blocked", "block_reason": "PAYMENT_IN_DISPUTE"}
    # A new failure of the same customer is paused from the start.
    assert failed_case(db_session, name).dispute_flag

    dispute(db_session, name, paid, WON)
    db_session.expire_all()
    assert not other.dispute_flag
    assert client.post(f"/cases/{other.id}/execute").json()["data"]["execution"]["status"] == "started"


# --- paying twice ------------------------------------------------------------


def test_second_payment_is_owed_back(db_session, name):
    simulator = get_simulator(name)
    case = failed_case(db_session, name, payment_id="PAYMENT1")
    deliver(db_session, name, simulator.pay_link(case.active_payment_link_id, **money(name), case_id=case.id))
    db_session.expire_all()
    # The first payment of the customer succeeds after all.
    extra = simulator.pay(**money(name), payment_id="PAYMENT1", order_id=case.order_id)
    deliver(db_session, name, extra)
    t = totals(db_session, case)
    assert (t.recovered, t.owed, t.net) == (case.amount, case.amount, case.amount)
    assert issues(db_session) == ["extra_payment"]

    deliver(db_session, name, simulator.refund("PAYMENT1", amount=case.amount, currency=case.currency))
    t = totals(db_session, case)
    assert (t.owed, t.refunded, t.net) == (0, 0, case.amount)
    assert issues(db_session) == []
    assert_balanced(db_session)


# --- any order of events -------------------------------------------------------


def test_books_balance_after_any_mix_of_events(db_session):
    """300 random events, some sent twice."""
    rng = random.Random(7)
    cases = {}
    for name in PROVIDER_NAMES:
        for number in range(3):
            case = paid_case(db_session, name, email=f"{name}{number}@example.com")
            cases[case.id] = (name, case.payment_id, case.amount, case.currency)
    for _ in range(300):
        case_id, (name, payment_id, amount, currency) = rng.choice(list(cases.items()))
        simulator = get_simulator(name)
        part = rng.randint(1, amount)
        if rng.random() < 0.3:
            webhook = simulator.refund(payment_id, amount=part // 10 + 1, currency=currency)
        else:
            webhook = simulator.dispute(
                payment_id,
                rng.choice(list(DisputeState)),
                amount=part,
                currency=currency,
                dispute_id=f"{payment_id}-{rng.randint(1, 3)}",
            )
        for _repeat in range(rng.choice([1, 1, 2])):
            deliver(db_session, name, webhook)
        assert 0 <= books.balance_of(db_session, name, payment_id) <= amount
    assert_balanced(db_session)
    for t in books.totals_by_case(db_session).values():
        assert min(t.refunded, t.held, t.lost, t.owed, t.net) >= 0
        assert t.net == t.recovered - t.refunded - t.held - t.lost


# --- reconciliation ------------------------------------------------------------


def test_clean_books_have_no_differences(db_session, name):
    case = paid_case(db_session, name)
    refund(db_session, name, case, case.amount)
    dispute(db_session, name, paid_case(db_session, name, email="b@example.com"), OPEN)
    failed_case(db_session, name, email="c@example.com")
    run = reconciliation.run(db_session)
    assert (run.issues, run.checked, run.not_checked) == ([], 3, 0)


def test_finds_a_payment_whose_webhook_was_lost(db_session, name):
    case = failed_case(db_session, name)
    get_simulator(name).pay_link(case.active_payment_link_id, **money(name), case_id=case.id)
    [issue] = reconciliation.run(db_session).issues
    assert (issue["kind"], issue["case_id"], issue["theirs"]) == ("payment_not_recorded", case.id, case.amount)


def test_finds_a_refund_whose_webhook_was_lost(db_session, name):
    case = paid_case(db_session, name)
    get_simulator(name).refund(case.payment_id, amount=1000, currency=case.currency)
    assert issues(db_session) == ["refund_missing" if name == "paypal" else "returned_differs"]


def test_finds_a_dispute_whose_webhook_was_lost(db_session, name):
    case = paid_case(db_session, name)
    get_simulator(name).dispute(case.payment_id, LOST, amount=case.amount, currency=case.currency)
    [issue] = reconciliation.run(db_session).issues
    assert (issue["kind"], issue["ours"], issue["theirs"]) == ("returned_differs", 0, case.amount)


def test_finds_changed_amounts_and_broken_books(db_session, name):
    case = paid_case(db_session, name)
    lines = list(db_session.scalars(select(LedgerLine)))
    for line in lines:
        line.amount = line.amount // 2  # still balanced, but wrong
    db_session.commit()
    assert issues(db_session) == ["amount_differs"]

    lines[0].amount += 1
    db_session.commit()
    assert "unbalanced" in issues(db_session)
    with pytest.raises(AssertionError):
        assert_balanced(db_session)
    assert case.id


def test_finds_a_payment_the_provider_does_not_know(db_session, name):
    case = paid_case(db_session, name)
    simulator = get_simulator(name)
    simulator.payments.clear()
    assert issues(db_session) == ["payment_unknown"]
    db_session.execute(delete(LedgerLine))
    db_session.execute(delete(LedgerTransaction))
    db_session.commit()
    assert issues(db_session) == ["not_in_ledger"]
    assert case.id


def test_finds_work_that_failed_for_good(client, db_session, name):
    stored_id = store(db_session, name, get_simulator(name).fail_payment(LOW_BALANCE, **money(name), email=EMAIL))
    from app.db.models import EventStore

    db_session.get(EventStore, stored_id).status = "failed"
    db_session.commit()
    assert issues(db_session) == ["failed_event"]
    assert client.get("/queue").json()["meta"]["failed"] == 1
    assert client.post(f"/queue/event/{stored_id}/retry").json()["data"]["status"] == "done"
    assert client.post(f"/queue/event/{stored_id}/retry").status_code == 409
    assert issues(db_session) == []


def test_payments_from_before_a_restart_are_not_reported(db_session, name):
    """In demo mode the simulated provider forgets everything on a restart."""
    from app.providers import registry

    paid_case(db_session, name)
    registry.reset()
    run = reconciliation.run(db_session)
    assert (run.issues, run.checked, run.not_checked) == ([], 0, 1)


# --- through the API -----------------------------------------------------------


def test_console_can_show_all_of_it(client, name):
    case_id = client.post("/demo/events/replay", json={"provider": name}).json()["data"]["case_id"]
    assert client.post(f"/demo/cases/{case_id}/refund", json={}).status_code == 409  # nothing paid yet
    client.post(f"/demo/cases/{case_id}/pay")
    assert client.post(f"/demo/cases/{case_id}/dispute", json={"state": "WON"}).status_code == 409
    assert client.post(f"/demo/cases/{case_id}/refund", json={"amount": 10**9}).status_code == 409
    assert client.post(f"/demo/cases/{case_id}/refund", json={"amount": 100}).status_code == 200
    assert client.post(f"/demo/cases/{case_id}/dispute", json={}).status_code == 200
    assert client.get("/ledger").json()["data"][0]["money_state"] == "DISPUTED"
    assert client.post(f"/demo/cases/{case_id}/dispute", json={"state": "LOST"}).status_code == 200

    [balances] = client.get("/ledger/balances").json()["data"]
    assert balances["balanced"] is True
    kinds = [t["kind"] for t in client.get(f"/ledger/transactions?case_id={case_id}").json()["data"]]
    assert sorted(kinds) == ["dispute_lost", "dispute_open", "payment", "refund"]
    assert client.get("/reconciliation").json()["data"] is None
    assert client.post("/reconciliation").json()["data"]["issues"] == []
    # PayPal does not say how much of a partly refunded payment is left.
    unknown = client.get("/reconciliation").json()["data"]["not_checked"]
    assert unknown == (1 if name == "paypal" else 0)


def test_actions_of_a_recovered_case_are_all_done(db_session, name):
    paid_case(db_session, name)
    assert {a.status for a in actions_of(db_session, "CREATE_PAYMENT_LINK")} == {"created"}
    assert only_case(db_session).id
    assert db_session.scalar(select(RecoveryCase)).dispute_flag is False
