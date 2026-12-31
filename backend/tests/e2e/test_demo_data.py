"""The sample cases of the demo."""
from collections import Counter

import pytest
from sqlalchemy import select

from app import demo_data
from app.config import get_settings
from app.db import audit_chain
from app.db.models import RecoveryCase


@pytest.fixture
def wanted(monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_data", True)


@pytest.mark.parametrize("quiet", [("00:00", "00:00"), ("00:00", "23:59")], ids=["day", "night"])
def test_every_kind_of_case_is_there(client, db_session, wanted, monkeypatch, quiet):
    monkeypatch.setattr(get_settings(), "quiet_hours_start", quiet[0])
    monkeypatch.setattr(get_settings(), "quiet_hours_end", quiet[1])
    assert demo_data.fill_if_empty(db_session) == len(demo_data._STEPS)
    db_session.expire_all()
    cases = db_session.scalars(select(RecoveryCase)).all()
    assert {c.pipeline for c in cases} == {"PAYMENT_FAILURE", "CHECKOUT_ABANDONMENT", "MANDATE_FAILURE"}
    assert {c.provider for c in cases} == {"razorpay", "stripe", "paypal"}
    statuses = Counter(c.status for c in cases)
    assert statuses["APPROVAL_REQUIRED"] == 2
    assert statuses["RECOVERED"] >= 6
    assert client.get("/metrics/summary").status_code == 200
    assert audit_chain.verify(db_session).intact


def test_a_demo_with_cases_is_left_alone(client, db_session, wanted):
    client.post("/demo/events/replay", json={})
    assert demo_data.fill_if_empty(db_session) == 0


@pytest.mark.parametrize("change", [{"demo_data": False}, {"demo_mode": False}])
def test_only_when_wanted_and_only_in_a_demo(db_session, wanted, monkeypatch, change):
    for key, value in change.items():
        monkeypatch.setattr(get_settings(), key, value)
    assert demo_data.fill_if_empty(db_session) == 0


def test_one_failing_sample_does_not_stop_the_others(db_session, wanted, monkeypatch):
    good = demo_data._STEPS[0]
    monkeypatch.setattr(demo_data, "_STEPS", (lambda db: 1 / 0, good))
    assert demo_data.fill_if_empty(db_session) == 1
