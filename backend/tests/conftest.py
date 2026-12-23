"""Shared pytest fixtures.

Tests run against SQLite (not Postgres) and fakeredis (not a real Redis
server) so the suite has zero external infra dependencies. Env vars are set
before any `app.*` module is imported, since settings/engine are constructed
at import time.
"""
import os
import tempfile
from pathlib import Path

# One database per process, so parts of the suite can run side by side.
_TEST_DB_PATH = Path(tempfile.mkdtemp(prefix="revenant_tests_")) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ["DEMO_MODE"] = "true"
os.environ["RAZORPAY_WEBHOOK_SECRET"] = "test_webhook_secret"
os.environ["RESEND_API_KEY"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["TTS_PROVIDER"] = "none"  # no calls to the Google voice service
# Never quiet, so results do not depend on the time of day the suite runs.
os.environ["QUIET_HOURS_START"] = "00:00"
os.environ["QUIET_HOURS_END"] = "00:00"

import fakeredis  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.ingestion.idempotency as idempotency_module  # noqa: E402
import app.services.razorpay_gateway as gateway_module  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import models  # noqa: E402,F401 -- registers tables on Base.metadata; do not remove
from app.db.session import Base, SessionLocal, engine  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    get_settings.cache_clear()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    fake_redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(idempotency_module, "get_redis", lambda: fake_redis)
    monkeypatch.setattr(idempotency_module, "_redis_client", None)

    gateway_module._gateway_singleton = None

    yield

    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def db_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
