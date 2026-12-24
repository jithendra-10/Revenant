"""Customer data is not readable in the database or the logs."""
import logging

import pytest
from sqlalchemy import inspect, select, text

from app import crypto
from app.config import get_settings
from app.db.models import AuditLog, Dispute, LedgerTransaction, RecoveryCase
from app.db.repositories import create_tracked_order, record_audit
from app.db.session import engine
from app.domain.enums import AuditEventType
from app.providers.registry import get_simulator
from app.redact import install_log_redaction, redact, redact_all
from app.services import work_queue
from tests.helpers import OTP, DisputeState, count, deliver, failed_case, money, paid_case

EMAIL, PHONE = "Asha.Rao@example.com", "+919812345678"
SECRETS = ("asha.rao", "9812345678", "upi-asha")


def _whole_database(db) -> str:
    tables = inspect(engine).get_table_names()
    return "\n".join(str(row) for t in tables for row in db.execute(text(f'SELECT * FROM "{t}"'))).lower()


@pytest.mark.parametrize("name", ["razorpay", "stripe", "paypal"])
def test_no_table_holds_readable_customer_data(db_session, client, name):
    webhook = get_simulator(name).fail_payment(
        OTP, **money(name), email=EMAIL, phone=PHONE, method="card", card="upi-asha"
    )
    # Through the real address, which also stores the original message.
    assert client.post(f"/webhooks/{name}", content=webhook.body, headers=webhook.headers).status_code == 200
    case = db_session.scalar(select(RecoveryCase))
    assert case.customer_email.lower() == EMAIL.lower()  # the app can read it
    link = case.active_payment_link_id
    simulator = get_simulator(name)
    paid = simulator.pay_link(link, amount=case.amount, currency=case.currency, case_id=case.id)
    deliver(db_session, name, paid)
    create_tracked_order(
        db_session, provider=name, order_id="o1", amount=1, currency="INR", customer_email=EMAIL, customer_phone=PHONE
    )
    db_session.commit()
    client.post(f"/cases/{case.id}/stop", json={"reason": f"{EMAIL} called from {PHONE}"})
    everything = _whole_database(db_session)
    assert case.id in everything
    for secret in SECRETS:
        assert secret not in everything


def test_a_dispute_still_finds_the_customers_other_cases(db_session):
    other = failed_case(db_session, "stripe", email="ASHA.rao@example.com")
    paid = paid_case(db_session, "stripe", email=EMAIL)
    payment_id = db_session.scalar(select(LedgerTransaction.payment_id).where(LedgerTransaction.case_id == paid.id))
    dispute = get_simulator("stripe").dispute(
        payment_id, DisputeState.OPEN, amount=paid.amount, currency=paid.currency
    )
    deliver(db_session, "stripe", dispute)
    db_session.expire_all()
    assert db_session.get(RecoveryCase, other.id).dispute_flag
    assert db_session.scalar(select(Dispute)).customer_email_key == crypto.email_key(EMAIL)
    assert count(db_session, Dispute) == 1


def test_searching_an_encrypted_column_fails_loudly(db_session):
    with pytest.raises(TypeError, match="lookup key"):
        select(RecoveryCase).where(RecoveryCase.customer_email == EMAIL)
    db_session.scalars(select(RecoveryCase).where(RecoveryCase.customer_email.is_(None)))


def test_encryption_detects_changes():
    sealed = crypto.encrypt("secret", "a.b")
    assert sealed != crypto.encrypt("secret", "a.b")  # equal values do not look equal
    assert crypto.decrypt(sealed, "a.b") == "secret"
    changed = sealed[:-6] + ("A" if sealed[-6] != "A" else "B") + sealed[-5:]
    for value, context in ((sealed, "a.c"), (changed, "a.b"), ("secret", "a.b")):
        with pytest.raises(crypto.DataKeyError):
            crypto.decrypt(value, context)


@pytest.mark.parametrize("key", ["", "too short"])
def test_the_app_does_not_start_without_a_key(monkeypatch, key):
    from fastapi.testclient import TestClient

    from app.main import app

    live = get_settings().model_copy(update={"demo_mode": False, "data_key": key})
    monkeypatch.setattr("app.crypto.get_settings", lambda: live)
    with pytest.raises(crypto.DataKeyError), TestClient(app):
        pass


@pytest.mark.parametrize(
    "message, safe",
    [
        ("mail to asha.rao+x@mail.example.co.in failed", "mail to [email] failed"),
        ("call +91 98123 45678 now", "call [phone] now"),
        ("call 9812345678", "call [phone]"),
        ("case_9812345678ab at 1760000000, 480000 paise", "case_9812345678ab at 1760000000, 480000 paise"),
        ("2026-01-02T03:04:05.123456+00:00 pay_12", "2026-01-02T03:04:05.123456+00:00 pay_12"),
    ],
)
def test_redaction(message, safe):
    assert redact(message) == safe
    assert redact_all({"a": [message, 5, None]}) == {"a": [safe, 5, None]}


def test_logs_and_tracebacks_hide_customers(caplog):
    install_log_redaction()
    try:
        raise ValueError(f"{EMAIL} refused")
    except ValueError as exc:
        logging.getLogger("x").exception("Failed for %s: %s", PHONE, exc)
    assert "[email] refused" in caplog.text and "Traceback" in caplog.text
    assert not any(secret in caplog.text.lower() for secret in SECRETS)


def test_stored_errors_and_reasons_hide_customers(db_session):
    row = failed_case(db_session, "stripe")
    entry = record_audit(
        db_session, case_id=row.id, event_type=AuditEventType.APPROVED, metadata={"reason": f"{EMAIL} called"}
    )
    assert db_session.get(AuditLog, entry.id).event_metadata == {"reason": "[email] called"}

    class Work:
        attempts = 1

    work_queue.fail_attempt(Work, f"RuntimeError: {EMAIL}")
    assert Work.last_error == "RuntimeError: [email]"
