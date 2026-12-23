"""Idempotency tests (spec section 20.3, T-ID-01)."""
from tests.webhook.test_signature import _payload_bytes, _sign
from app.config import get_settings


def test_id01_duplicate_webhook_suppressed(client):
    settings = get_settings()
    body = _payload_bytes("evt_dup_test_001")
    signature = _sign(body, settings.razorpay_webhook_secret)
    headers = {"X-Razorpay-Signature": signature}

    first = client.post("/webhooks/razorpay", content=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["data"]["status"] == "accepted"

    second = client.post("/webhooks/razorpay", content=body, headers=headers)
    assert second.status_code == 200
    assert second.json()["data"]["status"] == "duplicate_suppressed"

    cases = client.get("/cases").json()["data"]
    assert len(cases) == 1


def test_id01b_demo_duplicate_endpoint(client):
    replay = client.post("/demo/events/replay", json={"amount": 480000})
    assert replay.status_code == 200

    event_id = None
    audit = client.get("/audit").json()["data"]
    for entry in audit:
        if entry["event_type"] == "WEBHOOK_RECEIVED":
            event_id = entry["metadata"]["event_id"]
            break
    assert event_id is not None

    dup = client.post("/demo/webhook/duplicate", json={"event_id": event_id, "event_type": "payment.failed"})
    assert dup.status_code == 200
    assert dup.json()["data"]["status"] == "duplicate_suppressed"
