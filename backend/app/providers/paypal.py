"""PayPal adapter.

Webhooks: https://developer.paypal.com/api/rest/webhooks/rest/
Card response codes: https://developer.paypal.com/api/rest/sandbox/card-testing/

Recovery links are invoices, not PayPal "payment links", because those can be
paid any number of times.
"""
import json
import time
from typing import Any, Mapping

import httpx

from app.domain.money import decimals, to_minor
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

_SIGNATURE_FIELDS = {
    "auth_algo": "paypal-auth-algo",
    "cert_url": "paypal-cert-url",
    "transmission_id": "paypal-transmission-id",
    "transmission_sig": "paypal-transmission-sig",
    "transmission_time": "paypal-transmission-time",
}

# Card response code or subscription reason code -> (reason, source)
_FAILURES = {
    "5120": ("insufficient_funds", "customer"),
    "5400": ("expired_card", "customer"),
    "00N7": ("invalid_card", "customer"),
    "1330": ("invalid_card", "customer"),
    "0500": ("bank_declined", "bank"),
    "5100": ("bank_declined", "bank"),
    # Possible fraud: never help these through with a link.
    "5180": ("restricted", "bank"),
    "9500": ("restricted", "bank"),
    "9520": ("restricted", "bank"),
    "PAYMENT_DENIED": ("bank_declined", "bank"),
    "PAYER_CANNOT_PAY": ("bank_declined", "customer"),
    "INTERNAL_SERVER_ERROR": ("network_error", "gateway"),
    "SENDING_LIMIT_EXCEEDED": ("limit_exceeded", "customer"),
    "TRANSACTION_RECEIVING_LIMIT_EXCEEDED": ("limit_exceeded", "business"),
    "PAYER_ACCOUNT_RESTRICTED": ("restricted", "customer"),
    "PAYEE_ACCOUNT_RESTRICTED": ("restricted", "business"),
    "CURRENCY_MISMATCH": ("restricted", "business"),
}

_PAYMENT_STATUSES = {
    "COMPLETED": PaymentStatus.CAPTURED,
    "PARTIALLY_REFUNDED": PaymentStatus.CAPTURED,
    "REFUNDED": PaymentStatus.CAPTURED,
    "DECLINED": PaymentStatus.FAILED,
    "DENIED": PaymentStatus.FAILED,
    "FAILED": PaymentStatus.FAILED,
}

_NO_DECIMALS = {"HUF", "JPY", "TWD"}


def _money(value: dict | None) -> tuple[int | None, str | None]:
    if not value:
        return None, None
    currency = value.get("currency_code") or value["currency"]  # the second is the older "sale" format
    return to_minor(value.get("value") or value["total"], currency), currency


def _amount(minor: int, currency: str) -> dict[str, str]:
    places = 0 if currency in _NO_DECIMALS else decimals(currency)
    return {"currency_code": currency, "value": f"{minor / 10 ** decimals(currency):.{places}f}"}


def _failure(code: str | None) -> Failure:
    if not code:
        return Failure()
    reason, source = _FAILURES.get(code, (code.lower(), None))
    return Failure(code=code, reason=reason, source=source)


def _capture_failure(capture: dict) -> Failure:
    code = (capture.get("processor_response") or {}).get("response_code")
    return _failure(code or (capture.get("status_details") or {}).get("reason"))


class PayPalProvider(PaymentProvider):
    name = "paypal"

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        webhook_id: str,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
    ):
        super().__init__(base_url, transport=transport)
        self._credentials = (client_id, client_secret)
        self._webhook_id = webhook_id
        self._token = ""
        self._token_expires = 0.0

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        if time.time() >= self._token_expires:
            token = super()._request(
                "POST", "/v1/oauth2/token", auth=self._credentials, data={"grant_type": "client_credentials"}
            )
            self._token = token["access_token"]
            self._token_expires = time.time() + token["expires_in"] - 60
        headers = {"Authorization": f"Bearer {self._token}", **kwargs.pop("headers", {})}
        return super()._request(method, path, headers=headers, **kwargs)

    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> bool:
        fields = {name: headers.get(header) for name, header in _SIGNATURE_FIELDS.items()}
        if not self._webhook_id or not all(fields.values()):
            return False
        try:
            json.loads(raw_body)
        except ValueError:
            return False
        # PayPal needs the event exactly as it was sent, so the raw bytes are
        # placed in the request instead of being parsed and written again.
        envelope = json.dumps({**fields, "webhook_id": self._webhook_id}).encode()
        body = envelope[:-1] + b', "webhook_event": ' + raw_body + b"}"
        result = self._request(
            "POST",
            "/v1/notifications/verify-webhook-signature",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        return result.get("verification_status") == "SUCCESS"

    def parse_event(self, raw_body: bytes, headers: Mapping[str, str]) -> PaymentEvent:
        body = json.loads(raw_body)
        event_id, event_type = body.get("id"), body.get("event_type")
        if not event_id or not event_type:
            raise MalformedEventError("no event id or type")
        return PaymentEvent(
            provider=self.name,
            event_id=event_id,
            event_type=event_type,
            **self._event_fields(event_type, body.get("resource") or {}),
        )

    def _event_fields(self, event_type: str, resource: dict) -> dict[str, Any]:
        if event_type in {"PAYMENT.CAPTURE.DENIED", "PAYMENT.CAPTURE.DECLINED", "PAYMENT.CAPTURE.COMPLETED"}:
            amount, currency = _money(resource.get("amount"))
            completed = event_type == "PAYMENT.CAPTURE.COMPLETED"
            related = (resource.get("supplementary_data") or {}).get("related_ids") or {}
            return {
                "kind": EventKind.PAYMENT_CAPTURED if completed else EventKind.PAYMENT_FAILED,
                "payment_id": resource.get("id"),
                "order_id": related.get("order_id"),
                "amount": amount,
                "currency": currency,
                "payment_method": "paypal",
                "failure": Failure() if completed else _capture_failure(resource),
            }

        if event_type == "INVOICING.INVOICE.PAID":
            invoice = resource.get("invoice") or resource
            # The same event is sent for part payments and pending ones.
            if invoice.get("status") == "PAID":
                payments = invoice.get("payments") or {}
                amount, currency = _money(payments.get("paid_amount") or invoice.get("amount"))
                transactions = payments.get("transactions") or [{}]
                return {
                    "kind": EventKind.PAYMENT_CAPTURED,
                    "payment_id": transactions[-1].get("payment_id") or invoice.get("id"),
                    "case_id": (invoice.get("detail") or {}).get("reference"),
                    "amount": amount,
                    "currency": currency,
                    "payment_method": "paypal",
                }

        if event_type == "BILLING.SUBSCRIPTION.PAYMENT.FAILED":
            billing = resource.get("billing_info") or {}
            last = billing.get("last_failed_payment") or {}
            amount, currency = _money(last.get("amount") or billing.get("outstanding_balance"))
            return {
                "kind": EventKind.SUBSCRIPTION_CHARGE_FAILED,
                "subscription_id": resource.get("id"),
                "amount": amount,
                "currency": currency,
                "payment_method": "paypal",
                "failure": _failure(last.get("reason_code")),
                "customer_email": (resource.get("subscriber") or {}).get("email_address"),
            }

        if event_type == "PAYMENT.SALE.COMPLETED" and resource.get("billing_agreement_id"):
            amount, currency = _money(resource.get("amount"))
            return {
                "kind": EventKind.SUBSCRIPTION_CHARGED,
                "payment_id": resource.get("id"),
                "subscription_id": resource["billing_agreement_id"],
                "amount": amount,
                "currency": currency,
                "payment_method": "paypal",
            }

        return {"kind": EventKind.OTHER}

    def _payment(self, raw: dict, *, order_id: str | None = None) -> PaymentRecord:
        amount, currency = _money(raw["amount"])
        related = (raw.get("supplementary_data") or {}).get("related_ids") or {}
        return PaymentRecord(
            id=raw["id"],
            status=_PAYMENT_STATUSES.get(raw["status"], PaymentStatus.PENDING),
            amount=amount,
            currency=currency,
            order_id=order_id or related.get("order_id"),
            method="paypal",
            failure=_capture_failure(raw),
        )

    def _order(self, raw: dict) -> OrderRecord:
        amount, currency = _money(raw["purchase_units"][0]["amount"])
        return OrderRecord(
            id=raw["id"],
            paid=any(p.status == PaymentStatus.CAPTURED for p in self._captures(raw)),
            amount=amount,
            currency=currency,
            customer_email=(raw.get("payer") or {}).get("email_address"),
        )

    def _captures(self, order: dict) -> list[PaymentRecord]:
        return [
            self._payment(capture, order_id=order["id"])
            for unit in order.get("purchase_units") or []
            for capture in (unit.get("payments") or {}).get("captures") or []
        ]

    def fetch_payment(self, payment_id: str) -> PaymentRecord | None:
        raw = self._get(f"/v2/payments/captures/{payment_id}")
        return self._payment(raw) if raw else None

    def fetch_order(self, order_id: str) -> OrderRecord | None:
        raw = self._get(f"/v2/checkout/orders/{order_id}")
        return self._order(raw) if raw else None

    def find_payments_for_order(self, order_id: str) -> list[PaymentRecord]:
        raw = self._get(f"/v2/checkout/orders/{order_id}")
        return self._captures(raw) if raw else []

    def fetch_subscription(self, subscription_id: str) -> SubscriptionRecord | None:
        raw = self._get(f"/v1/billing/subscriptions/{subscription_id}")
        if not raw:
            return None
        billing = raw.get("billing_info") or {}
        outstanding, currency = _money(billing.get("outstanding_balance"))
        failed = billing.get("last_failed_payment") or {}
        paid = not outstanding and not billing.get("failed_payments_count") and bool(billing.get("last_payment"))
        amount = outstanding
        if paid:
            amount, currency = _money(billing["last_payment"]["amount"])
        status = {
            "SUSPENDED": SubscriptionStatus.PAUSED,
            "CANCELLED": SubscriptionStatus.CANCELLED,
            "EXPIRED": SubscriptionStatus.EXPIRED,
        }.get(raw["status"], SubscriptionStatus.ACTIVE if paid else SubscriptionStatus.PAST_DUE)
        return SubscriptionRecord(
            id=raw["id"],
            status=status,
            last_charge_paid=paid,
            amount=amount,
            currency=currency,
            method="paypal",
            failure=Failure() if paid else _failure(failed.get("reason_code")),
        )

    def is_subscription_charge(self, payment_id: str) -> bool:
        return False  # PayPal reports these only as sales, never as captures

    def create_order(self, *, amount: int, currency: str, reference: str) -> OrderRecord:
        raw = self._request(
            "POST",
            "/v2/checkout/orders",
            json={
                "intent": "CAPTURE",
                "purchase_units": [{"reference_id": reference, "amount": _amount(amount, currency)}],
            },
            headers={"PayPal-Request-Id": f"order-{reference}", "Prefer": "return=representation"},
        )
        return self._order(raw)

    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expires_at: int, case_id: str, idempotency_key: str
    ) -> PaymentLink:
        invoice = self._request(
            "POST",
            "/v2/invoicing/invoices",
            json={
                "detail": {"currency_code": currency, "reference": case_id, "note": description},
                "items": [{"name": description, "quantity": "1", "unit_amount": _amount(amount, currency)}],
            },
            headers={"Prefer": "return=representation"},
        )
        # Revenant sends the message itself, so PayPal only returns the link.
        sent = self._request(
            "POST",
            f"/v2/invoicing/invoices/{invoice['id']}/send",
            json={"send_to_recipient": False, "send_to_invoicer": False},
        )
        return PaymentLink(id=invoice["id"], url=sent["href"], expires_at=None)

    def retry_subscription(self, subscription_id: str, *, max_amount: int, idempotency_key: str) -> RetryResult:
        subscription = self.fetch_subscription(subscription_id)
        if not subscription or subscription.last_charge_paid or not subscription.amount:
            return RetryResult("not_sent", "No unpaid balance to charge")
        try:
            self._request(
                "POST",
                f"/v1/billing/subscriptions/{subscription_id}/capture",
                json={
                    "note": "Retry of a failed subscription payment",
                    "capture_type": "OUTSTANDING_BALANCE",
                    "amount": _amount(min(subscription.amount, max_amount), subscription.currency),
                },
                headers={"PayPal-Request-Id": idempotency_key},
            )
        except ProviderError as exc:
            if exc.status == 422:
                issues = (exc.body or {}).get("details") or [{}]
                return RetryResult("declined", issues[0].get("issue"))
            raise
        return RetryResult("requested")
