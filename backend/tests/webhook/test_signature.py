"""Webhook signature verification tests (spec section 20.4, T-WH-01, T-WH-02)."""
import hashlib
import hmac
import json

from app.config import get_settings


def _sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _payload_bytes(event_id: str) -> bytes:
    payload = {
        "event": "payment.failed",
        "id": event_id,
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_wh_test_001",
                    "amount": 480000,
                    "currency": "INR",
                    "method": "upi",
                    "error_code": "BAD_REQUEST_ERROR",
                    "error_source": "customer",
                    "error_reason": "otp_not_completed",
                }
            }
        },
    }
    return json.dumps(payload).encode("utf-8")


def test_wh01_accepts_valid_signature(client):
    settings = get_settings()
    body = _payload_bytes("evt_wh_valid_001")
    signature = _sign(body, settings.razorpay_webhook_secret)

    response = client.post(
        "/webhooks/razorpay", content=body, headers={"X-Razorpay-Signature": signature}
    )

    assert response.status_code == 200


def test_wh02_rejects_invalid_signature(client):
    body = _payload_bytes("evt_wh_invalid_001")

    response = client.post(
        "/webhooks/razorpay", content=body, headers={"X-Razorpay-Signature": "invalid_signature_value"}
    )

    assert response.status_code == 400
    cases = client.get("/cases").json()["data"]
    assert len(cases) == 0


def test_wh03_rejects_missing_signature_header(client):
    body = _payload_bytes("evt_wh_missing_sig_001")
    response = client.post("/webhooks/razorpay", content=body)
    assert response.status_code == 400
