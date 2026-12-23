"""A new database is built by Alembic alone, and matches the models."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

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
    db.close()
    _alembic(path, "upgrade", "head")
    db = sqlite3.connect(path)
    assert db.execute("SELECT provider, event_id FROM event_store").fetchall() == [("razorpay", "evt_1")]
    db.close()
