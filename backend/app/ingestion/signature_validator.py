"""Razorpay webhook signature verification (FR-2).

Must be called and must pass before any database write happens for a
webhook-triggered case -- see ingestion/webhook_router.py.
"""
import hashlib
import hmac


def verify_signature(raw_body: bytes, signature: str | None, secret: str) -> bool:
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
