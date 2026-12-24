"""Request ids, logs, request numbers and the monitoring endpoints (Phase 7)."""
import json
import logging

import pytest
from sqlalchemy import select

from app import monitoring
from app.config import get_settings
from app.db.models import AuditLog, EventStore
from app.domain.enums import WorkStatus
from app.monitoring import JsonFormatter, RequestStats, quantile_ms


@pytest.fixture(autouse=True)
def _new_numbers():
    monitoring.stats.reset()


def _lines(caplog) -> list[dict]:
    return [r.fields | {"message": r.getMessage()} for r in caplog.records if r.name == "app.requests"]


# --- request ids and logs --------------------------------------------------------


def test_one_id_links_the_answer_and_the_audit_log(client, db_session):
    answer = client.post("/demo/events/replay", json={"amount": 480000})
    request_id = answer.headers["x-request-id"]
    case_id = answer.json()["data"]["case_id"]
    entries = db_session.scalars(select(AuditLog).where(AuditLog.case_id == case_id)).all()
    assert entries and {e.correlation_id for e in entries} == {request_id}


def test_the_caller_cannot_choose_the_id(client):
    answer = client.get("/health", headers={"X-Request-ID": "mine"})
    assert answer.headers["x-request-id"] != "mine"
    assert client.get("/health").headers["x-request-id"] != answer.headers["x-request-id"]


def test_each_request_is_one_log_line_without_the_query(client, caplog):
    with caplog.at_level(logging.INFO, logger="app.requests"):
        client.get("/cases?status=secret-value")
        client.get("/cases/someone@example.com")
    first, second = _lines(caplog)
    assert (first["method"], first["route"], first["status"]) == ("GET", "/cases", 200)
    assert first["duration_ms"] >= 0
    assert "secret-value" not in json.dumps(first)
    assert (second["route"], second["path"], second["status"]) == ("/cases/{case_id}", "/cases/[email]", 404)


def test_json_lines_are_valid_and_redacted():
    try:
        raise ValueError("no such customer: asha@example.com")
    except ValueError:
        record = logging.getLogger("x").makeRecord(
            "x", logging.ERROR, __file__, 1, 'He said "no"\nto %s', ("asha@example.com",), __import__("sys").exc_info()
        )
    token = monitoring.request_id.set("abc")
    line = JsonFormatter().format(record)
    monitoring.request_id.reset(token)
    data = json.loads(line)
    assert "\n" not in line and "asha" not in line
    assert (data["level"], data["request_id"]) == ("ERROR", "abc")
    assert "ValueError" in data["error"]


# --- numbers -----------------------------------------------------------------------


def test_quantiles_come_from_the_buckets():
    counts = [0] * 12
    counts[1] = 90  # 5 to 10 ms
    counts[6] = 10  # 250 to 500 ms
    assert 5 <= quantile_ms(counts, 0.5) <= 10
    assert 250 <= quantile_ms(counts, 0.95) <= 500
    assert quantile_ms([0] * 12, 0.5) is None


def test_numbers_are_grouped_by_route_and_not_by_address():
    numbers = RequestStats()
    numbers.add("GET", "/cases/{case_id}", 200, 0.01)
    numbers.add("GET", "/cases/{case_id}", 500, 0.01)
    numbers.add("MADEUP", "other", 404, 0.01)
    result = numbers.snapshot()
    assert result["routes"][0]["requests"] == 2 and result["routes"][0]["server_errors"] == 1
    assert {r["method"] for r in result["routes"]} == {"GET", "OTHER"}
    assert result["per_minute"][-1]["requests"] + (result["per_minute"][-2]["requests"] if len(result["per_minute"]) > 1 else 0) == 3


def test_unknown_addresses_share_one_group(client):
    for number in range(5):
        client.get(f"/nothing-here-{number}")
    routes = client.get("/monitoring").json()["data"]["requests"]["routes"]
    assert [r["requests"] for r in routes if r["route"] == "other"] == [5]


def test_the_screen_shows_waiting_and_failed_work(client, db_session):
    client.post("/demo/events/replay", json={"amount": 480000})
    row = db_session.scalar(select(EventStore))
    row.status = WorkStatus.FAILED.value
    db_session.commit()
    data = client.get("/monitoring").json()["data"]
    assert data["queues"]["events"]["failed"] == 1
    assert data["queues"]["events"]["oldest_due_seconds"] == 0
    assert "raw" not in data["requests"]


def test_webhook_delay_is_measured(client):
    client.post("/demo/events/replay", json={"amount": 480000})
    delay = client.get("/monitoring").json()["data"]["webhooks_last_hour"]
    assert delay["sample"] == 1 and 0 <= delay["p95_seconds"] < 30


# --- endpoints ---------------------------------------------------------------------


def test_ready_needs_the_database(nobody, monkeypatch):
    assert nobody.get("/health/ready").status_code == 200
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    def broken(*_args, **_kwargs):
        raise OperationalError("SELECT 1", {}, Exception("down"))

    monkeypatch.setattr(Session, "execute", broken)
    assert nobody.get("/health/ready").status_code == 503
    assert nobody.get("/health").status_code == 200


def test_prometheus_needs_its_token(nobody, client, monkeypatch):
    path = "/monitoring/prometheus"
    assert client.get(path, headers={"Authorization": "Bearer "}).status_code == 401  # no token is set
    monkeypatch.setattr(get_settings(), "metrics_token", "t0ken")
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    client.post("/demo/events/replay", json={"amount": 480000})
    answer = client.get(path, headers={"Authorization": "Bearer t0ken"})
    assert answer.status_code == 200
    text = answer.text
    assert 'revenant_http_requests_total{method="POST",route="/demo/events/replay",status="200"} 1' in text
    assert 'revenant_queue_items{queue="events",status="failed"} 0' in text
    assert 'revenant_cases{status="PAYMENT_PENDING"} 1' in text
    buckets = [
        int(line.rsplit(" ", 1)[1])
        for line in text.splitlines()
        if line.startswith("revenant_http_request_duration_seconds_bucket") and "/demo/events/replay" in line
    ]
    assert buckets == sorted(buckets) and buckets[-1] == 1


# --- a public demo --------------------------------------------------------------------


def test_a_demo_role_works_again_after_a_visitor_switched_it_off(client, sign_in, nobody):
    nobody.post("/demo/login", json={"role": "admin"})
    from fastapi.testclient import TestClient

    other = TestClient(nobody.app)
    other.post("/demo/login", json={"role": "operator"})
    users = nobody.post("/demo/login", json={"role": "admin"}) and nobody.get("/users").json()["data"]
    operator = next(u for u in users if u["username"] == "demo-operator")
    assert nobody.patch(f"/users/{operator['id']}", json={"is_active": False}).status_code == 200
    assert other.get("/cases").status_code == 401
    assert other.post("/demo/login", json={"role": "operator"}).status_code == 200
    assert other.get("/cases").status_code == 200


def test_the_simulation_size_is_limited(client):
    assert client.post("/evaluation/run", json={"batch_size": 1_000_000}).status_code == 422


# --- answers stay fast under load --------------------------------------------------------


def _send(client):
    from app.providers.registry import get_simulator
    from app.providers.simulated import SimulatedFailure

    hook = get_simulator("razorpay").fail_payment(SimulatedFailure("otp_not_completed"), amount=480000, currency="INR")
    answer = client.post("/webhooks/razorpay", content=hook.body, headers=dict(hook.headers))
    assert answer.status_code == 200
    return answer.json()["data"]["queue_id"]


def _status(client, queue_id) -> str:
    return client.get(f"/events/{queue_id}").json()["data"]["status"]


def test_a_webhook_waits_in_the_queue_while_all_workers_are_busy(client):
    from app.ingestion import webhook_router

    busy = get_settings().webhooks_at_once
    for _ in range(busy):
        assert webhook_router._workers.acquire(blocking=False)
    try:
        first = _send(client)
        assert _status(client, first) == "pending"
    finally:
        for _ in range(busy):
            webhook_router._workers.release()
    second = _send(client)  # whoever works next also does what was left
    assert [_status(client, q) for q in (first, second)] == ["done", "done"]


def test_a_failing_webhook_does_not_keep_a_worker_busy(client, monkeypatch):
    from app.ingestion import events

    monkeypatch.setattr(events, "_dispatch", lambda *_: 1 / 0)
    assert _status(client, _send(client)) == "pending"  # planned for later, and the request ended
    monkeypatch.undo()
    assert _status(client, _send(client)) == "done"


def test_the_backend_can_serve_the_console(tmp_path):
    """In a new process, because the setting is read when the app is loaded."""
    import os
    import subprocess
    import sys

    (tmp_path / "index.html").write_text("<div id=root>")
    code = (
        "from fastapi.testclient import TestClient; from app.main import app; c = TestClient(app);"
        "print(c.get('/').text, c.get('/health').json()['status'], c.get('/cases').status_code)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=os.environ | {"CONSOLE_DIR": str(tmp_path)}, capture_output=True, text=True,
    )  # fmt: skip
    assert result.stdout.split("\n")[0] == "<div id=root> ok 401", result.stderr[-500:]
