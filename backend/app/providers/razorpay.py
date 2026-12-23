"""Razorpay adapter.

Webhooks: https://razorpay.com/docs/webhooks/validate-test/
Subscriptions: https://razorpay.com/docs/webhooks/subscriptions/
"""
import hashlib
import hmac
import json
from typing import Any, Mapping

import httpx

from app.providers.base import (
    EventKind,
    Failure,
    MalformedEventError,
    OrderRecord,
    PaymentEvent,
    PaymentLink,
    PaymentProvider,
    PaymentRecord,
    PaymentStatus,
    ProviderError,
    RetryResult,
    SubscriptionRecord,
    SubscriptionStatus,
)

_EVENT_KINDS = {
    "payment.failed": EventKind.PAYMENT_FAILED,
    "payment.captured": EventKind.PAYMENT_CAPTURED,
    "payment_link.paid": EventKind.PAYMENT_CAPTURED,
    # There is no "charge failed" event: the subscription goes to pending while
    # Razorpay retries, then to halted.
    "subscription.pending": EventKind.SUBSCRIPTION_CHARGE_FAILED,
    "subscription.halted": EventKind.SUBSCRIPTION_CHARGE_FAILED,
    "subscription.charged": EventKind.SUBSCRIPTION_CHARGED,
}

_PAYMENT_STATUSES = {
    "failed": PaymentStatus.FAILED,
    "captured": PaymentStatus.CAPTURED,
    "refunded": PaymentStatus.CAPTURED,
}

_SUBSCRIPTION_STATUSES = {
    "pending": SubscriptionStatus.PAST_DUE,
    "halted": SubscriptionStatus.HALTED,
    "paused": SubscriptionStatus.PAUSED,
    "cancelled": SubscriptionStatus.CANCELLED,
    "completed": SubscriptionStatus.EXPIRED,
    "expired": SubscriptionStatus.EXPIRED,
}


def _case_id(entity: dict) -> str | None:
    notes = entity.get("notes")  # an empty list, not an object, when there are none
    return notes.get("case_id") if isinstance(notes, dict) else None


def _failure(payment: dict) -> Failure:
    return Failure(
        code=payment.get("error_code"),
        reason=payment.get("error_reason"),
        source=payment.get("error_source"),
        step=payment.get("error_step"),
    )


class RazorpayProvider(PaymentProvider):
    name = "razorpay"

    def __init__(
        self, *, key_id: str, key_secret: str, webhook_secret: str, transport: httpx.BaseTransport | None = None
    ):
        super().__init__("https://api.razorpay.com/v1", transport=transport, auth=(key_id, key_secret))
        self._webhook_secret = webhook_secret

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
        signature = headers.get("x-razorpay-signature")
        if not signature or not self._webhook_secret:
            return False
        expected = hmac.new(self._webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected.encode(), signature.encode())

    def parse_event(self, raw_body: bytes, headers: Mapping[str, str]) -> PaymentEvent:
        body = json.loads(raw_body)
        event_type = body.get("event")
        if not event_type:
            raise MalformedEventError("no event type")
        entities = {name: value.get("entity") or {} for name, value in (body.get("payload") or {}).items()}
        payment = entities.get("payment", {})
        return PaymentEvent(
            provider=self.name,
            # The ID is only in the header. Without it, the same body is the same event.
            event_id=headers.get("x-razorpay-event-id") or f"sha256_{hashlib.sha256(raw_body).hexdigest()}",
            event_type=event_type,
            kind=_EVENT_KINDS.get(event_type, EventKind.OTHER),
            payment_id=payment.get("id"),
            order_id=payment.get("order_id"),
            subscription_id=entities.get("subscription", {}).get("id"),
            case_id=_case_id(entities.get("payment_link", {})) or _case_id(payment),
            amount=payment.get("amount"),
            currency=payment.get("currency"),
            payment_method=payment.get("method"),
            failure=_failure(payment),
            customer_email=payment.get("email"),
            customer_phone=payment.get("contact"),
        )

    def _is_not_found(self, exc: ProviderError) -> bool:
        # Razorpay answers 400, not 404, for an unknown id.
        description = ((exc.body or {}).get("error") or {}).get("description") or ""
        return exc.status == 404 or (exc.status == 400 and "does not exist" in description)

    def _payment(self, raw: dict) -> PaymentRecord:
        return PaymentRecord(
            id=raw["id"],
            status=_PAYMENT_STATUSES.get(raw["status"], PaymentStatus.PENDING),
            amount=raw["amount"],
            currency=raw["currency"],
            order_id=raw.get("order_id"),
            method=raw.get("method"),
            failure=_failure(raw),
            customer_email=raw.get("email"),
            customer_phone=raw.get("contact"),
        )

    def _order(self, raw: dict) -> OrderRecord:
        return OrderRecord(id=raw["id"], paid=raw["status"] == "paid", amount=raw["amount"], currency=raw["currency"])

    def fetch_payment(self, payment_id: str) -> PaymentRecord | None:
        raw = self._get(f"/payments/{payment_id}")
        return self._payment(raw) if raw else None

    def fetch_order(self, order_id: str) -> OrderRecord | None:
        raw = self._get(f"/orders/{order_id}")
        return self._order(raw) if raw else None

    def find_payments_for_order(self, order_id: str) -> list[PaymentRecord]:
        return [self._payment(p) for p in (self._get(f"/orders/{order_id}/payments") or {}).get("items", [])]

    def fetch_subscription(self, subscription_id: str) -> SubscriptionRecord | None:
        raw = self._get(f"/subscriptions/{subscription_id}")
        if not raw:
            return None
        # The status alone does not prove payment: a halted subscription becomes
        # active again without charging the invoices it missed.
        invoices = (self._get("/invoices", subscription_id=subscription_id) or {}).get("items", [])
        latest: dict[str, Any] = max(invoices, key=lambda i: i.get("created_at") or 0, default={})
        return SubscriptionRecord(
            id=raw["id"],
            status=_SUBSCRIPTION_STATUSES.get(raw["status"], SubscriptionStatus.ACTIVE),
            last_charge_paid=latest.get("status") == "paid",
            last_payment_id=latest.get("payment_id"),
            amount=latest.get("amount"),
            currency=latest.get("currency"),
            method=raw.get("payment_method"),
        )

    def is_subscription_charge(self, payment_id: str) -> bool:
        invoice_id = (self._get(f"/payments/{payment_id}") or {}).get("invoice_id")
        return bool(invoice_id and (self._get(f"/invoices/{invoice_id}") or {}).get("subscription_id"))

    def create_order(self, *, amount: int, currency: str, reference: str) -> OrderRecord:
        body = {"amount": amount, "currency": currency, "receipt": reference}
        return self._order(self._request("POST", "/orders", json=body))

    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expires_at: int, case_id: str, idempotency_key: str
    ) -> PaymentLink:
        link = self._request(
            "POST",
            "/payment_links",
            json={
                "amount": amount,
                "currency": currency,
                "description": description,
                "expire_by": expires_at,
                "reference_id": idempotency_key[:40],
                "notes": {"case_id": case_id},
            },
        )
        return PaymentLink(id=link["id"], url=link["short_url"], expires_at=expires_at)

    def retry_subscription(self, subscription_id: str, *, max_amount: int, idempotency_key: str) -> RetryResult:
        # Razorpay has no API to retry a charge. It retries by itself the next day.
        return RetryResult("scheduled_by_provider", "Razorpay retries the charge automatically")
