"""Actions on cases that are finished, stopped or waiting must be refused with
409, and must not reach the payment provider."""
import pytest

from app.providers.registry import get_simulator


def _fail(client, **fields) -> str:
    return client.post("/demo/events/replay", json=fields).json()["data"]["case_id"]


def _status(client, case_id: str) -> str:
    return client.get(f"/cases/{case_id}").json()["data"]["status"]


def test_stopped_case_cannot_act(client):
    case_id = _fail(client, amount=1500000)
    assert client.post(f"/cases/{case_id}/stop", json={"reason": "customer called"}).status_code == 200

    response = client.post(f"/cases/{case_id}/execute")

    assert response.status_code == 409
    assert response.json()["detail"]["error"]["code"] == "CASE_NOT_ACTIONABLE"
    assert get_simulator("razorpay").links == {}
    events = client.get(f"/cases/{case_id}/events").json()["data"]
    assert events[-1]["event_type"] == "SAFETY_GATE_BLOCKED"  # the attempt is on record


@pytest.mark.parametrize("pay_first", [False, True])
def test_executed_and_recovered_cases_cannot_act_again(client, pay_first):
    case_id = _fail(client)
    if pay_first:
        client.post(f"/demo/cases/{case_id}/pay")
    before = _status(client, case_id)

    assert client.post(f"/cases/{case_id}/execute").status_code == 409
    assert _status(client, case_id) == before
    assert len(get_simulator("razorpay").links) == 1


def test_execute_cannot_skip_approval(client):
    case_id = _fail(client, amount=1500000)
    assert client.post(f"/cases/{case_id}/execute").status_code == 409
    assert _status(client, case_id) == "APPROVAL_REQUIRED"
    assert get_simulator("razorpay").links == {}


@pytest.mark.parametrize("prefix", ["/cases", "/approvals"])
def test_rejecting_twice_is_a_conflict(client, approver, prefix):
    case_id = _fail(client, amount=1500000)
    assert approver.post(f"{prefix}/{case_id}/reject", json={"reason": "no"}).status_code == 200
    assert _status(client, case_id) == "STOPPED"

    assert approver.post(f"{prefix}/{case_id}/reject", json={"reason": "no"}).status_code == 409
    assert approver.post(f"{prefix}/{case_id}/approve", json={}).status_code == 409


@pytest.mark.parametrize("route", ["stop", "recommend"])
def test_illegal_transition_is_a_conflict(client, route):
    case_id = _fail(client)
    client.post(f"/demo/cases/{case_id}/pay")
    assert client.post(f"/cases/{case_id}/{route}").status_code == 409


def test_demo_payment_recovers_every_pipeline(client):
    failed = _fail(client)
    client.post("/demo/orders/create", json={"amount": 350000})
    abandoned = client.post("/demo/scanner/run", json={}).json()["data"]["cases_created"][0]
    retry, link = (
        client.post("/demo/mandates/fail", json={"error_reason": reason}).json()["data"]["case_id"]
        for reason in ("insufficient_balance", "expired_card")
    )

    for case_id in (failed, abandoned, retry, link):
        assert client.post(f"/demo/cases/{case_id}/pay").status_code == 200
        assert client.post(f"/demo/cases/{case_id}/pay").status_code == 409  # already paid

    assert _status(client, retry) == "MANDATE_RECOVERED"
    assert {_status(client, c) for c in (failed, abandoned, link)} == {"RECOVERED"}
    assert len(client.get("/ledger").json()["data"]) == 4
    assert client.get("/metrics/summary").json()["data"]["recovered_cases"] == 4
