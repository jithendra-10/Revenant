"""Shared pytest fixtures.

Tests run against SQLite unless TEST_DATABASE_URL is set, and without Redis, so the suite has
zero external infra dependencies. Env vars are set
before any `app.*` module is imported, since settings/engine are constructed
at import time.
"""
import os
import tempfile
from pathlib import Path

# One database per process, so parts of the suite can run side by side.
_TEST_DB_PATH = Path(tempfile.mkdtemp(prefix="revenant_tests_")) / "test.db"
# CI also runs the suite against PostgreSQL. Everything in that database is dropped.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ["DEMO_MODE"] = "true"
os.environ["RAZORPAY_WEBHOOK_SECRET"] = "test_webhook_secret"
os.environ["RESEND_API_KEY"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["TTS_PROVIDER"] = "none"  # no calls to the Google voice service
# Never quiet, so results do not depend on the time of day the suite runs.
os.environ["QUIET_HOURS_START"] = "00:00"
os.environ["QUIET_HOURS_END"] = "00:00"
os.environ["DATA_KEY"] = "only-for-tests-0123456789-0123456789"
os.environ["WORKER_IN_APP"] = "false"  # tests run the queues themselves

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

import app.providers.registry as provider_registry  # noqa: E402
from app.api.security import COOKIE  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import models  # noqa: E402,F401 -- registers tables on Base.metadata; do not remove
from app.db.session import Base, SessionLocal, engine  # noqa: E402
from app.domain.enums import Role  # noqa: E402
from app.services import auth  # noqa: E402


@event.listens_for(engine, "connect")
def _do_not_wait_for_the_disk(connection, _record):
    """Only guards against a power cut, and makes the suite many times slower."""
    if engine.dialect.name != "sqlite":
        return
    connection.execute("PRAGMA synchronous = OFF")
    connection.execute("PRAGMA journal_mode = MEMORY")


@pytest.fixture(autouse=True)
def _fresh_state():
    get_settings.cache_clear()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    provider_registry.reset()

    yield

    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def db_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _sign_in(test_client: TestClient, role: Role) -> TestClient:
    with SessionLocal() as db:
        user = models.User(username=f"test-{role.value}", role=role.value)
        db.add(user)
        db.flush()
        test_client.cookies.set(COOKIE, auth.start_session(db, user))
        db.commit()
    return test_client


@pytest.fixture
def nobody():
    """Not signed in."""
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def sign_in(nobody):
    """A separate browser for each role."""
    return lambda role: _sign_in(TestClient(nobody.app), Role(role))


@pytest.fixture
def client(nobody):
    """Signed in as an operator."""
    return _sign_in(nobody, Role.OPERATOR)


@pytest.fixture
def approver(sign_in):
    return sign_in("approver")
