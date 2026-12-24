"""A new database is built by Alembic alone, and matches the models."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app import crypto
from app.db import audit_chain
from app.db.models import Dispute, EventStore, PaymentAttempt
from app.services import fraud

BACKEND = Path(__file__).resolve().parents[1]


def _alembic(path: Path, *args: str) -> None:
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path.as_posix()}"}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_migrations_build_the_current_schema(tmp_path):
    # `check` fails if the models have a change that no migration covers.
    for args in (["upgrade", "head"], ["check"], ["downgrade", "base"]):
        _alembic(tmp_path / "new.db", *args)


def test_old_rows_become_razorpay_rows(tmp_path):
    path = tmp_path / "old.db"
    _alembic(path, "upgrade", "0002")
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO event_store (id, event_id, event_type, payload, processed, received_at)"
            " VALUES ('1', 'evt_1', 'payment.failed', '{}', 1, '2026-01-01')"
        )
        db.execute(
            "INSERT INTO event_store (id, event_id, event_type, payload, processed, received_at)"
            " VALUES ('2', 'evt_2', 'payment.failed', '{}', 0, '2026-01-01')"
        )
    db.close()
    _alembic(path, "upgrade", "head")
    db = sqlite3.connect(path)
    events = db.execute("SELECT provider, event_id, status FROM event_store ORDER BY event_id").fetchall()
    assert events == [("razorpay", "evt_1", "done"), ("razorpay", "evt_2", "failed")]
    db.close()


def test_old_recoveries_are_copied_into_balanced_books(tmp_path):
    path = tmp_path / "old.db"
    _alembic(path, "upgrade", "0003")
    columns = (
        "id, case_id, provider, payment_id, pipeline, original_amount, recovered_amount, currency, verified_by,"
        " verified_at, demo_data, simulated"
    )
    with sqlite3.connect(path) as db:
        for ledger_id, payment_id, amount in (("l1", "pay_1", 5000), ("l2", None, 700), ("l3", "pay_1", 5000)):
            db.execute(
                f"INSERT INTO recovery_ledger ({columns}) VALUES"
                " (?, 'case_1', 'stripe', ?, 'PAYMENT_FAILURE', 5000, ?, 'USD', 'stripe_webhook', '2026-01-01', 1, 0)",
                (ledger_id, payment_id, amount),
            )
    db.close()
    _alembic(path, "upgrade", "head")
    db = sqlite3.connect(path)
    # l3 is the same payment again, so it is not counted twice.
    totals = db.execute("SELECT account, SUM(amount) FROM ledger_lines GROUP BY account ORDER BY account").fetchall()
    assert totals == [("PROVIDER_BALANCE", 5700), ("RECOVERED_PAYMENTS", -5700)]
    db.close()
    _alembic(path, "downgrade", "0003")


def test_old_customer_data_is_encrypted_and_old_audit_rows_are_sealed(tmp_path):
    path = tmp_path / "old.db"
    _alembic(path, "upgrade", "0005")
    now = "2026-01-01 00:00:00.000000"
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO event_store (id, provider, event_id, event_type, payload, normalized, status, attempts,"
            " received_at) VALUES ('1', 'stripe', 'e', 't', '{\"email\": \"a@b.co\"}', NULL, 'done', 1, ?)",
            (now,),
        )
        db.execute(
            "INSERT INTO disputes (id, provider, dispute_id, customer_email, amount, currency, state, booked_amount,"
            " created_at, updated_at) VALUES ('1', 'stripe', 'd', 'A@b.co', 1, 'USD', 'OPEN', 0, ?, ?)",
            (now, now),
        )
        db.execute(
            "INSERT INTO payment_attempts (id, provider, payment_id, email_key, phone_key, instrument_key, amount,"
            " currency, captured, outage, occurred_at) VALUES ('1', 'stripe', 'p', 'a@b.co', '919812345678', 'old', 1,"
            " 'USD', 0, 0, ?)",
            (now,),
        )
        for number in range(3):
            db.execute(
                "INSERT INTO audit_log (id, event_type, actor, event_metadata, timestamp) VALUES (?, 'X', 'system',"
                " '{\"b\": 1.5, \"a\": null}', ?)",
                (str(number), now),
            )
    db.close()
    _alembic(path, "upgrade", "head")

    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with Session(engine) as db:
        assert "a@b.co" not in str([db.execute(text(f"SELECT * FROM {t}")).all() for t in ("event_store", "disputes")])
        assert db.scalar(select(EventStore)).payload == {"email": "a@b.co"}
        dispute, attempt = db.scalar(select(Dispute)), db.scalar(select(PaymentAttempt))
        assert dispute.customer_email == "A@b.co"
        assert dispute.customer_email_key == attempt.email_key == crypto.email_key("a@b.co")
        assert attempt.phone_key == fraud._phone_key("+91 98123 45678")
        report = audit_chain.verify(db)
        assert (report.problem, report.checked) == (None, 3)
    engine.dispose()

    _alembic(path, "downgrade", "0005")
    db = sqlite3.connect(path)
    assert db.execute("SELECT payload FROM event_store").fetchone() == ('{"email": "a@b.co"}',)
    assert db.execute("SELECT customer_email FROM disputes").fetchone() == ("A@b.co",)
    db.close()
