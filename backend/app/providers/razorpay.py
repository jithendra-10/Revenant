"""Razorpay adapter.

Webhooks: https://razorpay.com/docs/webhooks/validate-test/
Subscriptions: https://razorpay.com/docs/webhooks/subscriptions/
Refunds and disputes: https://razorpay.com/docs/webhooks/refunds, .../disputes
"""
import hashlib
import hmac
import json
from typing import Any, Mapping

import httpx

from app.providers.base import (
    DisputeRecord,
    DisputeState,
    EventKind,
    Failure,
    LinkState,
    MalformedEventError,
    OrderRecord,
    PaymentEvent,
    PaymentLink,
    PaymentProvider,
    PaymentRecord,
    PaymentStatus,
    ProviderError,
    RetryResult,
    SettleResult,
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
    "subscription.halted": EventKind.SUBSCRIPTION_STOPPED,
    "subscription.cancelled": EventKind.SUBSCRIPTION_STOPPED,
    "subscription.charged": EventKind.SUBSCRIPTION_CHARGED,
    "refund.processed": EventKind.REFUNDED,
    "refund.failed": EventKind.REFUND_FAILED,
    "payment.dispute.created": EventKind.DISPUTE,
    "payment.dispute.won": EventKind.DISPUTE,
    "payment.dispute.lost": EventKind.DISPUTE,
    "payment.dispute.closed": EventKind.DISPUTE,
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


def _dispute_state(dispute: dict) -> DisputeState:
    match dispute.get("status"):
        case "won":
            return DisputeState.WON
        case "lost":
            return DisputeState.LOST
        case "closed":
            return DisputeState.LOST if dispute.get("amount_deducted") else DisputeState.CLOSED
    # The phases "fraud" and "retrieval" are questions, not yet a chargeback.
    asking = dispute.get("phase") in {"fraud", "retrieval"} and not dispute.get("amount_deducted")
    return DisputeState.INQUIRY if asking else DisputeState.OPEN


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


def _instrument(payment: dict) -> str | None:
    """Razorpay does not promise the same card id for every payment with one card,
    so this uses the first and last digits. Rarely, two cards share them."""
    card = payment.get("card") or {}
    first = card.get("iin") or card.get("token_iin")
    if first and card.get("last4"):
        return f"{first}-{card['last4']}"
    return (payment.get("vpa") or "").lower() or None


class RazorpayProvider(PaymentProvider):
    name = "razorpay"
    can_settle_subscription = False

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
        subscription = entities.get("subscription", {})
        # A refund or dispute can be for part of the payment, so its own amount counts.
        subject = entities.get("refund") or entities.get("dispute") or {}
        money = subject or payment
        return PaymentEvent(
            provider=self.name,
            # The ID is only in the header. Without it, the same body is the same event.
            event_id=headers.get("x-razorpay-event-id") or f"sha256_{hashlib.sha256(raw_body).hexdigest()}",
            event_type=event_type,
            kind=_EVENT_KINDS.get(event_type, EventKind.OTHER),
            payment_id=payment.get("id") or subject.get("payment_id"),
            order_id=payment.get("order_id"),
            subscription_id=subscription.get("id"),
            invoice_id=payment.get("invoice_id"),
            reference_id=subject.get("id"),
            subscription_status=_SUBSCRIPTION_STATUSES.get(subscription.get("status")),
            dispute_state=_dispute_state(subject) if "dispute" in entities else None,
            case_id=_case_id(entities.get("payment_link", {})) or _case_id(payment),
            amount=money.get("amount"),
            currency=money.get("currency"),
            payment_method=payment.get("method"),
            failure=_failure(payment),
            instrument=_instrument(payment),
            occurred_at=body.get("created_at"),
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
            refunded=raw.get("amount_refunded") or 0,
            order_id=raw.get("order_id"),
            method=raw.get("method"),
            failure=_failure(raw),
            instrument=_instrument(raw),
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

    def fetch_link_payment(self, link_id: str) -> PaymentRecord | None:
        link = self._get(f"/payment_links/{link_id}") or {}
        payments = link.get("payments") or []
        return self.fetch_payment(payments[-1]["payment_id"]) if link.get("status") == "paid" and payments else None

    def fetch_disputes(self, payment_id: str) -> list[DisputeRecord]:
        found, skip, more = [], 0, True
        while more:  # this list cannot be filtered by payment
            page = self._get("/disputes", count=100, skip=skip) or {}
            items = page.get("items") or []
            found += [d for d in items if d["payment_id"] == payment_id]
            skip += len(items)
            more = bool(page.get("has_more") and items)
        return [DisputeRecord(id=d["id"], state=_dispute_state(d), amount=d["amount"]) for d in found]

    def is_subscription_charge(self, payment_id: str) -> bool:
        invoice_id = (self._get(f"/payments/{payment_id}") or {}).get("invoice_id")
        return bool(invoice_id and (self._get(f"/invoices/{invoice_id}") or {}).get("subscription_id"))

    def create_order(self, *, amount: int, currency: str, reference: str) -> OrderRecord:
        body = {"amount": amount, "currency": currency, "receipt": reference}
        return self._order(self._request("POST", "/orders", json=body))

    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expires_at: int, case_id: str, idempotency_key: str
    ) -> PaymentLink:
        # A second link with the same reference_id is refused, so a repeated
        # request finds the first one.
        reference = idempotency_key[:40]
        try:
            link = self._request(
                "POST",
                "/payment_links",
                json={
                    "amount": amount,
                    "currency": currency,
                    "description": description,
                    "expire_by": expires_at,
                    "reference_id": reference,
                    "notes": {"case_id": case_id},
                },
            )
        except ProviderError as exc:
            existing = self._get("/payment_links", reference_id=reference) if exc.status == 400 else None
            link = next(iter((existing or {}).get("payment_links") or []), None)
            if not link:
                raise
        return PaymentLink(id=link["id"], url=link["short_url"], expires_at=expires_at)

    def retry_subscription(self, subscription_id: str, *, max_amount: int, idempotency_key: str) -> RetryResult:
        # Razorpay has no API to retry a charge. It retries by itself the next day.
        return RetryResult("scheduled_by_provider", "Razorpay retries the charge automatically")

    def cancel_payment_link(self, link_id: str) -> LinkState:
        try:
            self._request("POST", f"/payment_links/{link_id}/cancel")
            return LinkState.CANCELLED
        except ProviderError as exc:
            if exc.status not in {400, 404}:
                raise
        link = self._get(f"/payment_links/{link_id}") or {}
        if link.get("status") == "created":
            raise ProviderError(self.name, "the payment link could not be cancelled")
        return {"paid": LinkState.PAID, "cancelled": LinkState.CANCELLED}.get(link.get("status"), LinkState.CLOSED)

    def settle_subscription(
        self, subscription_id: str, *, invoice_id: str | None, amount: int, currency: str, idempotency_key: str
    ) -> SettleResult:
        # Links are only sent for halted subscriptions, and those invoices are
        # never charged automatically.
        return SettleResult("not_needed", "Razorpay does not charge the invoices of a halted subscription")
