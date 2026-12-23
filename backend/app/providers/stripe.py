"""Stripe adapter. An "order" here is a Checkout Session.

Webhooks: https://docs.stripe.com/webhooks
Decline codes: https://docs.stripe.com/declines/codes
Disputes: https://docs.stripe.com/disputes/how-disputes-work
"""
import hashlib
import hmac
import json
import time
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

API_VERSION = "2026-12-16.endive"
_SIGNATURE_TOLERANCE_SECONDS = 300
_MAX_LINK_SECONDS = 24 * 3600 - 60  # Checkout Sessions last at most 24 hours

# decline code (or error code) -> (reason, source)
_FAILURES = {
    "insufficient_funds": ("insufficient_funds", "customer"),
    "authentication_required": ("authentication_failed", "customer"),
    "payment_intent_authentication_failure": ("authentication_failed", "customer"),
    "expired_card": ("expired_card", "customer"),
    "incorrect_cvc": ("invalid_card", "customer"),
    "incorrect_number": ("invalid_card", "customer"),
    "invalid_cvc": ("invalid_card", "customer"),
    "invalid_number": ("invalid_card", "customer"),
    "invalid_expiry_month": ("invalid_card", "customer"),
    "invalid_expiry_year": ("invalid_card", "customer"),
    "card_velocity_exceeded": ("limit_exceeded", "bank"),
    "withdrawal_count_limit_exceeded": ("limit_exceeded", "bank"),
    "duplicate_transaction": ("duplicate_transaction", "business"),
    "issuer_not_available": ("network_error", "bank"),
    "processing_error": ("network_error", "gateway"),
    "do_not_honor": ("bank_declined", "bank"),
    "generic_decline": ("bank_declined", "bank"),
    # Possible fraud: never help these through with a link.
    "fraudulent": ("restricted", "bank"),
    "lost_card": ("restricted", "bank"),
    "stolen_card": ("restricted", "bank"),
    "pickup_card": ("restricted", "bank"),
    "restricted_card": ("restricted", "bank"),
    "merchant_blacklist": ("restricted", "business"),
    "security_violation": ("restricted", "bank"),
}

_SUBSCRIPTION_STATUSES = {
    "past_due": SubscriptionStatus.PAST_DUE,
    "incomplete": SubscriptionStatus.PAST_DUE,
    "unpaid": SubscriptionStatus.HALTED,
    "paused": SubscriptionStatus.PAUSED,
    "canceled": SubscriptionStatus.CANCELLED,
    "incomplete_expired": SubscriptionStatus.EXPIRED,
}


_DISPUTE_STATES = {
    "won": DisputeState.WON,
    "lost": DisputeState.LOST,
    "warning_closed": DisputeState.CLOSED,
    "prevented": DisputeState.CLOSED,
    "warning_needs_response": DisputeState.INQUIRY,
    "warning_under_review": DisputeState.INQUIRY,
}


def _form(value: Any, prefix: str = "") -> dict[str, str]:
    """{"a": {"b": [1]}} -> {"a[b][0]": "1"}, the format Stripe's API takes."""
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return {prefix: str(value)}
    flat: dict[str, str] = {}
    for key, item in items:
        flat.update(_form(item, f"{prefix}[{key}]" if prefix else str(key)))
    return flat


def _id(value: Any) -> str | None:
    """A related object is its id, or the whole object when expanded."""
    return value.get("id") if isinstance(value, dict) else value


def _failure(error: dict | None) -> Failure:
    if not error:
        return Failure()
    code = error.get("decline_code") or error.get("code")
    reason, source = _FAILURES.get(code, (code, None))
    return Failure(code=code, reason=reason, source=source)


def _invoice_subscription(invoice: dict) -> str | None:
    details = (invoice.get("parent") or {}).get("subscription_details") or {}
    return _id(details.get("subscription") or invoice.get("subscription"))  # the second is before API 2025-03-31


class StripeProvider(PaymentProvider):
    name = "stripe"
    max_link_seconds = _MAX_LINK_SECONDS

    def __init__(
        self, *, secret_key: str, webhook_secret: str, return_url: str, transport: httpx.BaseTransport | None = None
    ):
        super().__init__(
            "https://api.stripe.com/v1",
            transport=transport,
            headers={"Authorization": f"Bearer {secret_key}", "Stripe-Version": API_VERSION},
        )
        self._webhook_secret = webhook_secret
        self._return_url = return_url

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
        pairs = [part.strip().partition("=") for part in (headers.get("stripe-signature") or "").split(",")]
        timestamp = next((value for key, _, value in pairs if key == "t"), "")
        if not self._webhook_secret or not (timestamp.isascii() and timestamp.isdigit()):
            return False
        signed = timestamp.encode() + b"." + raw_body
        expected = hmac.new(self._webhook_secret.encode(), signed, hashlib.sha256).hexdigest()
        # Several v1 entries are normal while a secret is being replaced.
        matches = any(hmac.compare_digest(expected.encode(), v.encode()) for k, _, v in pairs if k == "v1")
        return matches and abs(time.time() - int(timestamp)) <= _SIGNATURE_TOLERANCE_SECONDS

    def parse_event(self, raw_body: bytes, headers: Mapping[str, str]) -> PaymentEvent:
        body = json.loads(raw_body)
        event_id, event_type = body.get("id"), body.get("type")
        if not event_id or not event_type:
            raise MalformedEventError("no event id or type")
        obj = (body.get("data") or {}).get("object") or {}
        return PaymentEvent(
            provider=self.name,
            event_id=event_id,
            event_type=event_type,
            occurred_at=body.get("created"),
            **self._event_fields(event_type, obj),
        )

    def _event_fields(self, event_type: str, obj: dict) -> dict[str, Any]:
        currency = (obj.get("currency") or "").upper() or None
        case_id = (obj.get("metadata") or {}).get("case_id")

        if event_type in {"payment_intent.payment_failed", "payment_intent.succeeded"}:
            payment = self._payment(obj)
            failed = event_type == "payment_intent.payment_failed"
            return {
                "kind": EventKind.PAYMENT_FAILED if failed else EventKind.PAYMENT_CAPTURED,
                "payment_id": payment.id,
                "case_id": case_id,
                "amount": payment.amount if failed else obj.get("amount_received", payment.amount),
                "currency": currency,
                "payment_method": payment.method,
                "failure": payment.failure,
                "instrument": payment.instrument,
                "customer_email": payment.customer_email,
                "customer_phone": payment.customer_phone,
            }

        if event_type in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
            # "completed" can come before the money does; then payment_status is unpaid.
            if obj.get("mode") == "payment" and obj.get("payment_status") == "paid":
                return {
                    "kind": EventKind.PAYMENT_CAPTURED,
                    "payment_id": _id(obj.get("payment_intent")),
                    "order_id": obj.get("id"),
                    "case_id": case_id,
                    "amount": obj.get("amount_total"),
                    "currency": currency,
                }

        if event_type in {"invoice.payment_failed", "invoice.paid"}:
            subscription_id = _invoice_subscription(obj)
            if subscription_id:
                failed = event_type == "invoice.payment_failed"
                return {
                    "kind": EventKind.SUBSCRIPTION_CHARGE_FAILED if failed else EventKind.SUBSCRIPTION_CHARGED,
                    "payment_id": obj.get("id"),
                    "invoice_id": obj.get("id"),
                    "subscription_id": subscription_id,
                    "amount": obj.get("amount_remaining") if failed else obj.get("amount_paid"),
                    "currency": currency,
                    "customer_email": obj.get("customer_email"),
                    "customer_phone": obj.get("customer_phone"),
                }

        if event_type in {"customer.subscription.updated", "customer.subscription.deleted"}:
            status = _SUBSCRIPTION_STATUSES.get(obj.get("status"))
            if status in {SubscriptionStatus.HALTED, SubscriptionStatus.CANCELLED, SubscriptionStatus.EXPIRED}:
                return {
                    "kind": EventKind.SUBSCRIPTION_STOPPED,
                    "subscription_id": obj.get("id"),
                    "subscription_status": status,
                }

        if event_type in {"refund.created", "refund.updated", "refund.failed"}:
            # A refund can stay pending first, and can fail even after it succeeded.
            kind = {
                "succeeded": EventKind.REFUNDED,
                "failed": EventKind.REFUND_FAILED,
                "canceled": EventKind.REFUND_FAILED,
            }.get(obj.get("status"), EventKind.OTHER)
            return {
                "kind": kind,
                "reference_id": obj.get("id"),
                "payment_id": _id(obj.get("payment_intent")),
                "amount": obj.get("amount"),
                "currency": currency,
            }

        if event_type in {"charge.dispute.created", "charge.dispute.funds_withdrawn", "charge.dispute.closed"}:
            return {
                "kind": EventKind.DISPUTE,
                "dispute_state": _DISPUTE_STATES.get(obj.get("status"), DisputeState.OPEN),
                "reference_id": obj.get("id"),
                "payment_id": _id(obj.get("payment_intent")),
                "amount": obj.get("amount"),
                "currency": currency,
            }

        return {"kind": EventKind.OTHER}

    def _payment(self, raw: dict) -> PaymentRecord:
        error = raw.get("last_payment_error") or {}
        method = error.get("payment_method") or {}
        billing = method.get("billing_details") or {}
        charge = raw.get("latest_charge")  # an object only when fetch_payment asked for it
        if raw["status"] == "succeeded":
            status = PaymentStatus.CAPTURED
        elif raw["status"] == "canceled" or (raw["status"] == "requires_payment_method" and error):
            status = PaymentStatus.FAILED
        else:
            status = PaymentStatus.PENDING
        return PaymentRecord(
            id=raw["id"],
            status=status,
            amount=raw["amount"],
            currency=raw["currency"].upper(),
            refunded=charge.get("amount_refunded") or 0 if isinstance(charge, dict) else 0,
            method=method.get("type") or next(iter(raw.get("payment_method_types") or []), None),
            failure=_failure(error),
            instrument=(method.get("card") or {}).get("fingerprint"),
            customer_email=raw.get("receipt_email") or billing.get("email"),
            customer_phone=billing.get("phone"),
        )

    def _order(self, raw: dict) -> OrderRecord:
        return OrderRecord(
            id=raw["id"],
            paid=raw.get("payment_status") == "paid",
            amount=raw["amount_total"],
            currency=raw["currency"].upper(),
            customer_email=(raw.get("customer_details") or {}).get("email") or raw.get("customer_email"),
        )

    def fetch_payment(self, payment_id: str) -> PaymentRecord | None:
        raw = self._get(f"/payment_intents/{payment_id}", **{"expand[]": "latest_charge"})
        return self._payment(raw) if raw else None

    def fetch_order(self, order_id: str) -> OrderRecord | None:
        raw = self._get(f"/checkout/sessions/{order_id}")
        return self._order(raw) if raw else None

    def find_payments_for_order(self, order_id: str) -> list[PaymentRecord]:
        payment_id = _id((self._get(f"/checkout/sessions/{order_id}") or {}).get("payment_intent"))
        payment = self.fetch_payment(payment_id) if payment_id else None
        return [payment] if payment else []

    def fetch_subscription(self, subscription_id: str) -> SubscriptionRecord | None:
        raw = self._get(f"/subscriptions/{subscription_id}", **{"expand[]": "latest_invoice"})
        if not raw:
            return None
        invoice = raw.get("latest_invoice") or {}
        paid = invoice.get("status") == "paid"
        # An invoice does not say why its charge failed; the payment behind it does.
        attempt = None
        if invoice and not paid:
            params = {"invoice": invoice["id"], "expand[]": "data.payment.payment_intent"}
            for item in (self._get("/invoice_payments", **params) or {}).get("data", []):
                intent = (item.get("payment") or {}).get("payment_intent")
                if isinstance(intent, dict):
                    attempt = self._payment(intent)
        return SubscriptionRecord(
            id=raw["id"],
            status=_SUBSCRIPTION_STATUSES.get(raw["status"], SubscriptionStatus.ACTIVE),
            last_charge_paid=paid,
            last_payment_id=invoice.get("id"),
            amount=invoice.get("amount_paid") if paid else invoice.get("amount_remaining"),
            currency=(invoice.get("currency") or "").upper() or None,
            method=attempt.method if attempt else None,
            failure=attempt.failure if attempt else Failure(),
        )

    def fetch_link_payment(self, link_id: str) -> PaymentRecord | None:
        session = self._get(f"/checkout/sessions/{link_id}") or {}
        payment_id = _id(session.get("payment_intent"))
        return self.fetch_payment(payment_id) if session.get("payment_status") == "paid" and payment_id else None

    def fetch_disputes(self, payment_id: str) -> list[DisputeRecord]:
        items = (self._get("/disputes", payment_intent=payment_id, limit=100) or {}).get("data", [])
        return [
            DisputeRecord(id=d["id"], state=_DISPUTE_STATES.get(d["status"], DisputeState.OPEN), amount=d["amount"])
            for d in items
        ]

    def charged_payment_id(self, payment_id: str | None) -> str | None:
        # invoice.paid names only the invoice. One that was marked as paid
        # outside Stripe has no payment behind it.
        if not payment_id or not payment_id.startswith("in_"):
            return payment_id
        items = (self._get("/invoice_payments", invoice=payment_id, status="paid") or {}).get("data", [])
        return next((_id(i["payment"].get("payment_intent")) for i in items if i.get("payment")), None)

    def is_subscription_charge(self, payment_id: str) -> bool:
        params = {
            "payment[type]": "payment_intent",
            "payment[payment_intent]": payment_id,
            "expand[]": "data.invoice",
        }
        items = (self._get("/invoice_payments", **params) or {}).get("data", [])
        return any(isinstance(i.get("invoice"), dict) and _invoice_subscription(i["invoice"]) for i in items)

    def _create_session(self, *, name: str, amount: int, currency: str, key: str, **extra: Any) -> dict:
        body = {
            "mode": "payment",
            "success_url": self._return_url,
            "line_items": [
                {
                    "quantity": 1,
                    "price_data": {
                        "currency": currency.lower(),
                        "unit_amount": amount,
                        "product_data": {"name": name},
                    },
                }
            ],
            **extra,
        }
        return self._request("POST", "/checkout/sessions", data=_form(body), headers={"Idempotency-Key": key})

    def create_order(self, *, amount: int, currency: str, reference: str) -> OrderRecord:
        return self._order(
            self._create_session(
                name=f"Order {reference}",
                amount=amount,
                currency=currency,
                key=f"order-{reference}",
                client_reference_id=reference,
            )
        )

    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expires_at: int, case_id: str, idempotency_key: str
    ) -> PaymentLink:
        session = self._create_session(
            name=description,
            amount=amount,
            currency=currency,
            key=idempotency_key,
            expires_at=min(expires_at, int(time.time()) + _MAX_LINK_SECONDS),
            metadata={"case_id": case_id},
            payment_intent_data={"metadata": {"case_id": case_id}},
        )
        return PaymentLink(id=session["id"], url=session["url"], expires_at=session["expires_at"])

    def retry_subscription(self, subscription_id: str, *, max_amount: int, idempotency_key: str) -> RetryResult:
        subscription = self.fetch_subscription(subscription_id)
        if not subscription or not subscription.last_payment_id or subscription.last_charge_paid:
            return RetryResult("not_sent", "No unpaid invoice to charge")
        if subscription.amount is None or subscription.amount > max_amount:
            return RetryResult("not_sent", "The invoice is now higher than the amount on this case")
        try:
            self._request(
                "POST", f"/invoices/{subscription.last_payment_id}/pay", headers={"Idempotency-Key": idempotency_key}
            )
        except ProviderError as exc:
            if exc.status == 402:
                return RetryResult("declined", _failure((exc.body or {}).get("error")).code)
            raise
        return RetryResult("requested")

    def cancel_payment_link(self, link_id: str) -> LinkState:
        try:
            self._request("POST", f"/checkout/sessions/{link_id}/expire")
            return LinkState.CANCELLED
        except ProviderError as exc:
            if exc.status not in {400, 404}:
                raise
        session = self._get(f"/checkout/sessions/{link_id}") or {}
        if session.get("status") == "open":
            raise ProviderError(self.name, "the checkout session could not be expired")
        return LinkState.PAID if session.get("status") == "complete" else LinkState.CLOSED

    def settle_subscription(
        self, subscription_id: str, *, invoice_id: str | None, amount: int, currency: str, idempotency_key: str
    ) -> SettleResult:
        if not invoice_id:
            subscription = self.fetch_subscription(subscription_id)
            invoice_id = subscription.last_payment_id if subscription else None
        invoice = self._get(f"/invoices/{invoice_id}") if invoice_id else None
        if not invoice:
            raise ProviderError(self.name, "the unpaid invoice was not found")
        if invoice["status"] != "open":
            return SettleResult("already_settled", f"The invoice is {invoice['status']}")
        if invoice["amount_remaining"] > amount:
            raise ProviderError(self.name, "the invoice is higher than the amount the customer paid")
        self._request(
            "POST",
            f"/invoices/{invoice_id}/pay",
            data=_form({"paid_out_of_band": "true"}),
            headers={"Idempotency-Key": idempotency_key},
        )
        return SettleResult("settled")
