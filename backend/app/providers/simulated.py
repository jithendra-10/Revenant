"""Stand-ins for the real provider servers, used in demo mode and in tests.

Each one answers the same HTTP requests with the same JSON shapes as the real
provider, and sends webhooks signed the same way. So the demo runs the real
adapter code; only the network is replaced. State is in memory, so it is lost
when the backend restarts.
"""
import binascii
import hashlib
import hmac
import json
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

import httpx

from app.domain.money import decimals


@dataclass(frozen=True)
class SimulatedFailure:
    """What goes wrong. Each simulator turns `reason` into its own code."""

    reason: str
    code: str | None = None
    source: str | None = None
    step: str | None = None


@dataclass(frozen=True)
class Webhook:
    headers: httpx.Headers
    body: bytes


def _new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:14]


class SimulatedProvider(ABC):
    default_currency = "USD"

    def __init__(self, secret: str):
        self.secret = secret
        self.payments: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.subscriptions: dict[str, dict] = {}
        self.links: dict[str, dict] = {}
        self.requests: list[tuple[str, str, Any]] = []  # for tests
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body: Any = request.content
        if "json" in request.headers.get("content-type", "") and "verify-webhook" not in request.url.path:
            body = json.loads(body or b"{}")
        elif "form" in request.headers.get("content-type", ""):
            body = dict(parse_qsl(body.decode()))
        self.requests.append((request.method, request.url.path, body))
        status, answer = self._answer(request, request.url.path.strip("/").split("/"), body)
        return httpx.Response(status, json=answer)

    @abstractmethod
    def _answer(self, request: httpx.Request, path: list[str], body: Any) -> tuple[int, Any]: ...

    # Things a customer or the provider does. Each returns the webhook to deliver.

    @abstractmethod
    def fail_payment(
        self, failure: SimulatedFailure, *, amount: int, currency: str, payment_id: str | None = None,
        order_id: str | None = None, method: str = "card", email: str | None = None, phone: str | None = None,
    ) -> Webhook: ...  # fmt: skip

    @abstractmethod
    def pay(
        self, *, amount: int, currency: str, payment_id: str | None = None, order_id: str | None = None,
        case_id: str | None = None,
    ) -> Webhook: ...  # fmt: skip

    @abstractmethod
    def pay_link(self, link_id: str, *, amount: int, currency: str, case_id: str) -> Webhook: ...

    @abstractmethod
    def fail_subscription(
        self, failure: SimulatedFailure, *, amount: int, currency: str, subscription_id: str | None = None,
        status: str | None = None, method: str = "card", email: str | None = None, phone: str | None = None,
    ) -> Webhook: ...  # fmt: skip

    @abstractmethod
    def charge_subscription(
        self, subscription_id: str, *, amount: int, currency: str, payment_id: str | None = None
    ) -> Webhook: ...


class SimulatedRazorpay(SimulatedProvider):
    default_currency = "INR"

    def __init__(self, secret: str):
        super().__init__(secret)
        self.invoices: dict[str, dict] = {}

    def _answer(self, request, path, body):
        match (request.method, *path[1:]):
            case ("GET", "payments", payment_id) if payment_id in self.payments:
                return 200, self.payments[payment_id]
            case ("GET", "orders", order_id) if order_id in self.orders:
                return 200, self.orders[order_id]
            case ("GET", "orders", order_id, "payments"):
                return 200, {"items": [p for p in self.payments.values() if p["order_id"] == order_id]}
            case ("GET", "subscriptions", subscription_id) if subscription_id in self.subscriptions:
                return 200, self.subscriptions[subscription_id]
            case ("GET", "invoices"):
                wanted = request.url.params.get("subscription_id")
                return 200, {"items": [i for i in self.invoices.values() if i["subscription_id"] == wanted]}
            case ("GET", "invoices", invoice_id) if invoice_id in self.invoices:
                return 200, self.invoices[invoice_id]
            case ("POST", "orders"):
                order = {"id": _new_id("order_"), "status": "created", **body}
                self.orders[order["id"]] = order
                return 200, order
            case ("POST", "payment_links"):
                link_id = _new_id("plink_")
                link = {"id": link_id, "status": "created", "short_url": f"https://rzp.io/simulated/{link_id}", **body}
                self.links[link_id] = link
                return 200, link
        return 400, {"error": {"code": "BAD_REQUEST_ERROR", "description": "The id provided does not exist"}}

    def _event(self, event_type: str, **entities: dict) -> Webhook:
        body = json.dumps(
            {
                "entity": "event",
                "event": event_type,
                "contains": list(entities),
                "payload": {name: {"entity": entity} for name, entity in entities.items()},
                "created_at": int(time.time()),
            }
        ).encode()
        signature = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        return Webhook(
            httpx.Headers({"X-Razorpay-Signature": signature, "x-razorpay-event-id": _new_id("evt_")}), body
        )

    def _payment(self, payment_id: str | None = None, **fields: Any) -> dict:
        payment = {
            "id": payment_id or _new_id("pay_"),
            "entity": "payment",
            "status": "captured",
            "order_id": None,
            "invoice_id": None,
            "method": "upi",
            "email": None,
            "contact": None,
            "notes": [],
            "error_code": None,
            "error_reason": None,
            "error_source": None,
            "error_step": None,
            **fields,
        }
        self.payments[payment["id"]] = payment
        return payment

    def _failed_payment(self, failure: SimulatedFailure, **fields: Any) -> dict:
        return self._payment(
            status="failed",
            error_code=failure.code or "BAD_REQUEST_ERROR",
            error_reason=failure.reason,
            error_source=failure.source or "customer",
            error_step=failure.step or "payment_authorization",
            **fields,
        )

    def fail_payment(
        self, failure, *, amount, currency, payment_id=None, order_id=None, method="upi", email=None, phone=None
    ):
        paid_since = self.payments.get(payment_id)  # a late webhook for a payment that has gone through
        payment = self._failed_payment(
            failure, payment_id=payment_id, order_id=order_id, amount=amount, currency=currency, method=method,
            email=email, contact=phone,
        )  # fmt: skip
        if paid_since:
            self.payments[payment_id] = paid_since
        return self._event("payment.failed", payment=payment)

    def pay(self, *, amount, currency, payment_id=None, order_id=None, case_id=None):
        order_id = order_id or self.payments.get(payment_id, {}).get("order_id")
        if order_id in self.orders:
            self.orders[order_id]["status"] = "paid"
        payment = self._payment(
            payment_id, amount=amount, currency=currency, order_id=order_id,
            notes={"case_id": case_id} if case_id else [],
        )  # fmt: skip
        return self._event("payment.captured", payment=payment)

    def pay_link(self, link_id, *, amount, currency, case_id):
        link = {"id": link_id, "status": "paid", "amount": amount, "notes": {"case_id": case_id}}
        payment = self._payment(amount=amount, currency=currency, order_id=_new_id("order_"))
        return self._event("payment_link.paid", payment_link=link, payment=payment)

    def fail_subscription(
        self, failure, *, amount, currency, subscription_id=None, status=None, method="card", email=None, phone=None
    ):
        subscription = {
            "id": subscription_id or _new_id("sub_"),
            "status": status or "pending",
            "payment_method": method,
            "notes": [],
        }
        self.subscriptions[subscription["id"]] = subscription
        invoice = {
            "id": _new_id("inv_"), "subscription_id": subscription["id"], "status": "issued", "amount": amount,
            "currency": currency, "payment_id": None, "created_at": time.time(),
        }  # fmt: skip
        self.invoices[invoice["id"]] = invoice
        payment = self._failed_payment(
            failure, amount=amount, currency=currency, method=method, email=email, contact=phone,
            invoice_id=invoice["id"],
        )  # fmt: skip
        return self._event("subscription.pending", subscription=subscription, payment=payment)

    def charge_subscription(self, subscription_id, *, amount, currency, payment_id=None):
        subscription = self.subscriptions.setdefault(subscription_id, {"id": subscription_id})
        subscription["status"] = "active"
        payment = self._payment(payment_id, amount=amount, currency=currency, method="card")
        for invoice in self.invoices.values():
            if invoice["subscription_id"] == subscription_id:
                invoice.update(status="paid", payment_id=payment["id"])
        return self._event("subscription.charged", subscription=subscription, payment=payment)


class SimulatedStripe(SimulatedProvider):
    _DECLINES = {
        "otp_not_completed": ("authentication_required", None),
        "insufficient_balance": ("card_declined", "insufficient_funds"),
        "expired_card": ("expired_card", "expired_card"),
        "limit_exceeded": ("card_declined", "card_velocity_exceeded"),
        "stolen_card": ("card_declined", "stolen_card"),
        "bank_declined": ("card_declined", "do_not_honor"),
    }

    def __init__(self, secret: str):
        super().__init__(secret)
        self.invoices: dict[str, dict] = {}
        self.declines_next_retry = False

    def _answer(self, request, path, body):
        params = request.url.params
        match (request.method, *path[1:]):
            case ("GET", "payment_intents", payment_id) if payment_id in self.payments:
                return 200, self.payments[payment_id]
            case ("GET", "checkout", "sessions", session_id) if session_id in self.orders:
                return 200, self.orders[session_id]
            case ("GET", "subscriptions", subscription_id) if subscription_id in self.subscriptions:
                subscription = self.subscriptions[subscription_id]
                return 200, {**subscription, "latest_invoice": self.invoices[subscription["latest_invoice"]]}
            case ("GET", "invoice_payments"):
                items = []
                for invoice in self.invoices.values():
                    intent = invoice["_intent"]
                    if params.get("invoice") == invoice["id"]:
                        items.append({"payment": {"type": "payment_intent", "payment_intent": self.payments[intent]}})
                    elif params.get("payment[payment_intent]") == intent:
                        items.append({"invoice": invoice, "payment": {"payment_intent": intent}})
                return 200, {"object": "list", "data": items}
            case ("POST", "invoices", invoice_id, "pay") if invoice_id in self.invoices:
                if self.declines_next_retry:
                    error = {"type": "card_error", "code": "card_declined", "decline_code": "insufficient_funds"}
                    return 402, {"error": error}
                return 200, self.invoices[invoice_id]
            case ("POST", "checkout", "sessions"):
                session = self._session(
                    amount=int(body["line_items[0][price_data][unit_amount]"]),
                    currency=body["line_items[0][price_data][currency]"],
                    case_id=body.get("payment_intent_data[metadata][case_id]"),
                    expires_at=int(body.get("expires_at") or time.time() + 86400),
                )
                return 200, session
        return 404, {"error": {"type": "invalid_request_error", "code": "resource_missing"}}

    def _session(self, *, amount: int, currency: str, case_id: str | None, expires_at: int, session_id=None) -> dict:
        session_id = session_id or _new_id("cs_test_")
        session = {
            "id": session_id,
            "object": "checkout.session",
            "mode": "payment",
            "status": "open",
            "payment_status": "unpaid",
            "payment_intent": None,
            "amount_total": amount,
            "currency": currency.lower(),
            "customer_details": None,
            "metadata": {"case_id": case_id} if case_id else {},
            "url": f"https://checkout.stripe.com/simulated/{session_id}",
            "expires_at": expires_at,
        }
        self.orders[session_id] = session
        if case_id:
            self.links[session_id] = session
        return session

    def _event(self, event_type: str, obj: dict) -> Webhook:
        public = {k: v for k, v in obj.items() if not k.startswith("_")}
        body = json.dumps(
            {"id": _new_id("evt_"), "object": "event", "type": event_type, "data": {"object": public}}
        ).encode()
        now = int(time.time())
        signature = hmac.new(self.secret.encode(), f"{now}.".encode() + body, hashlib.sha256).hexdigest()
        return Webhook(httpx.Headers({"Stripe-Signature": f"t={now},v1={signature}"}), body)

    def _intent(self, payment_id: str | None, *, amount: int, currency: str, **fields: Any) -> dict:
        intent = {
            "id": payment_id or _new_id("pi_"),
            "object": "payment_intent",
            "status": "succeeded",
            "amount": amount,
            "amount_received": amount,
            "currency": currency.lower(),
            "last_payment_error": None,
            "payment_method_types": ["card"],
            "receipt_email": None,
            "metadata": {},
            **fields,
        }
        self.payments[intent["id"]] = intent
        return intent

    def _failed_intent(self, failure: SimulatedFailure, payment_id=None, *, method="card", email=None, phone=None, **f):
        code, decline = self._DECLINES.get(failure.reason, ("card_declined", "generic_decline"))
        return self._intent(
            payment_id,
            status="requires_payment_method",
            amount_received=0,
            receipt_email=email,
            last_payment_error={
                "type": "card_error",
                "code": code,
                "decline_code": decline,
                "payment_method": {"type": "card", "billing_details": {"email": email, "phone": phone}},
            },
            **f,
        )

    def fail_payment(
        self, failure, *, amount, currency, payment_id=None, order_id=None, method="card", email=None, phone=None
    ):
        paid_since = self.payments.get(payment_id)
        intent = self._failed_intent(failure, payment_id, amount=amount, currency=currency, email=email, phone=phone)
        if paid_since:
            self.payments[payment_id] = paid_since
        if order_id in self.orders:
            self.orders[order_id]["payment_intent"] = intent["id"]
        return self._event("payment_intent.payment_failed", intent)

    def pay(self, *, amount, currency, payment_id=None, order_id=None, case_id=None):
        metadata = {"case_id": case_id} if case_id else {}
        intent = self._intent(payment_id, amount=amount, currency=currency, metadata=metadata)
        if order_id in self.orders:
            session = self.orders[order_id]
            session.update(status="complete", payment_status="paid", payment_intent=intent["id"])
            return self._event("checkout.session.completed", session)
        return self._event("payment_intent.succeeded", intent)

    def pay_link(self, link_id, *, amount, currency, case_id):
        if link_id not in self.orders:
            self._session(amount=amount, currency=currency, case_id=case_id, expires_at=0, session_id=link_id)
        return self.pay(amount=amount, currency=currency, order_id=link_id, case_id=case_id)

    def fail_subscription(
        self, failure, *, amount, currency, subscription_id=None, status=None, method="card", email=None, phone=None
    ):
        subscription_id = subscription_id or _new_id("sub_")
        intent = self._failed_intent(failure, amount=amount, currency=currency, email=email, phone=phone)
        invoice = self._invoice(subscription_id, intent["id"], amount, currency, email=email, phone=phone)
        self.subscriptions[subscription_id] = {
            "id": subscription_id,
            "status": {"cancelled": "canceled"}.get(status, status) or "past_due",
            "latest_invoice": invoice["id"],
        }
        return self._event("invoice.payment_failed", invoice)

    def _invoice(self, subscription_id, intent_id, amount, currency, *, email=None, phone=None) -> dict:
        invoice = {
            "id": _new_id("in_"),
            "object": "invoice",
            "status": "open",
            "parent": {"type": "subscription_details", "subscription_details": {"subscription": subscription_id}},
            "amount_due": amount,
            "amount_remaining": amount,
            "amount_paid": 0,
            "currency": currency.lower(),
            "customer_email": email,
            "customer_phone": phone,
            "_intent": intent_id,
        }
        self.invoices[invoice["id"]] = invoice
        return invoice

    def charge_subscription(self, subscription_id, *, amount, currency, payment_id=None):
        intent = self._intent(payment_id, amount=amount, currency=currency)
        subscription = self.subscriptions.setdefault(subscription_id, {"id": subscription_id, "latest_invoice": None})
        invoice = self.invoices.get(subscription["latest_invoice"]) or self._invoice(
            subscription_id, intent["id"], amount, currency
        )
        invoice.update(status="paid", amount_remaining=0, amount_paid=amount, _intent=intent["id"])
        subscription.update(status="active", latest_invoice=invoice["id"])
        return self._event("invoice.paid", invoice)


class SimulatedPayPal(SimulatedProvider):
    _CARD_CODES = {
        "otp_not_completed": "00N7",
        "insufficient_balance": "5120",
        "expired_card": "5400",
        "stolen_card": "9520",
    }
    _SUBSCRIPTION_CODES = {
        "limit_exceeded": "SENDING_LIMIT_EXCEEDED",
        "stolen_card": "PAYER_ACCOUNT_RESTRICTED",
    }

    def __init__(self, secret: str):
        super().__init__(secret)
        self.declines_next_retry = False

    def _answer(self, request, path, body):
        match (request.method, *path):
            case ("POST", "v1", "oauth2", "token"):
                return 200, {"access_token": "simulated", "expires_in": 32400}
            case ("POST", "v1", "notifications", "verify-webhook-signature"):
                sent = json.loads(body)
                raw_event = body.split(b'"webhook_event": ', 1)[1][:-1]
                expected = self._sign(sent["transmission_id"], sent["transmission_time"], raw_event)
                valid = sent["webhook_id"] == self.secret and sent["transmission_sig"] == expected
                return 200, {"verification_status": "SUCCESS" if valid else "FAILURE"}
            case ("GET", "v2", "payments", "captures", capture_id) if capture_id in self.payments:
                return 200, self.payments[capture_id]
            case ("GET", "v2", "checkout", "orders", order_id) if order_id in self.orders:
                return 200, self.orders[order_id]
            case ("POST", "v2", "checkout", "orders"):
                order = {"id": self._id(), "status": "CREATED", "purchase_units": body["purchase_units"]}
                self.orders[order["id"]] = order
                return 201, order
            case ("GET", "v1", "billing", "subscriptions", subscription_id) if subscription_id in self.subscriptions:
                return 200, self.subscriptions[subscription_id]
            case ("POST", "v1", "billing", "subscriptions", subscription_id, "capture") if (
                subscription_id in self.subscriptions
            ):
                if self.declines_next_retry:
                    return 422, {"name": "UNPROCESSABLE_ENTITY", "details": [{"issue": "PAYMENT_DENIED"}]}
                return 202, {}
            case ("POST", "v2", "invoicing", "invoices"):
                invoice = {"id": f"INV2-{self._id()}", "status": "DRAFT", **body}
                self.links[invoice["id"]] = invoice
                return 201, invoice
            case ("POST", "v2", "invoicing", "invoices", invoice_id, "send") if invoice_id in self.links:
                self.links[invoice_id]["status"] = "UNPAID"
                href = f"https://www.sandbox.paypal.com/invoice/p/simulated#{invoice_id}"
                return 200, {"href": href, "rel": "payer-view", "method": "GET"}
        return 404, {"name": "RESOURCE_NOT_FOUND"}

    @staticmethod
    def _id() -> str:
        return uuid.uuid4().hex[:17].upper()

    @staticmethod
    def _money(amount: int, currency: str) -> dict:
        return {"currency_code": currency, "value": f"{amount / 10 ** decimals(currency):.{decimals(currency)}f}"}

    def _sign(self, transmission_id: str, sent_at: str, raw_event: bytes) -> str:
        message = f"{transmission_id}|{sent_at}|{self.secret}|{binascii.crc32(raw_event)}"
        return hmac.new(b"simulated-paypal-key", message.encode(), hashlib.sha256).hexdigest()

    def _event(self, event_type: str, resource: dict) -> Webhook:
        body = json.dumps({"id": f"WH-{self._id()}", "event_type": event_type, "resource": resource}).encode()
        transmission_id = str(uuid.uuid4())
        sent_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        headers = {
            "PAYPAL-AUTH-ALGO": "SHA256withRSA",
            "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-simulated",
            "PAYPAL-TRANSMISSION-ID": transmission_id,
            "PAYPAL-TRANSMISSION-TIME": sent_at,
            "PAYPAL-TRANSMISSION-SIG": self._sign(transmission_id, sent_at, body),
        }
        return Webhook(httpx.Headers(headers), body)

    def _capture(self, capture_id, *, amount, currency, order_id, status, **fields) -> dict:
        capture = {
            "id": capture_id or self._id(),
            "status": status,
            "amount": self._money(amount, currency),
            "supplementary_data": {"related_ids": {"order_id": order_id}} if order_id else {},
            **fields,
        }
        self.payments[capture["id"]] = capture
        if order_id in self.orders:
            order = self.orders[order_id]
            order["purchase_units"][0].setdefault("payments", {}).setdefault("captures", []).append(capture)
            order["status"] = "COMPLETED"
        return capture

    def fail_payment(
        self, failure, *, amount, currency, payment_id=None, order_id=None, method="card", email=None, phone=None
    ):
        paid_since = self.payments.get(payment_id)
        if order_id not in self.orders:
            order_id = order_id or self._id()
            unit = {"amount": self._money(amount, currency)}
            self.orders[order_id] = {
                "id": order_id, "status": "APPROVED", "purchase_units": [unit], "payer": {"email_address": email}
            }  # fmt: skip
        capture = self._capture(
            payment_id, amount=amount, currency=currency, order_id=order_id, status="DECLINED",
            processor_response={"response_code": self._CARD_CODES.get(failure.reason, "5100")},
        )  # fmt: skip
        if paid_since:
            self.payments[payment_id] = paid_since
        return self._event("PAYMENT.CAPTURE.DECLINED", capture)

    def pay(self, *, amount, currency, payment_id=None, order_id=None, case_id=None):
        capture = self._capture(payment_id, amount=amount, currency=currency, order_id=order_id, status="COMPLETED")
        return self._event("PAYMENT.CAPTURE.COMPLETED", capture)

    def pay_link(self, link_id, *, amount, currency, case_id):
        invoice = self.links.setdefault(link_id, {"id": link_id, "detail": {"reference": case_id}})
        capture = self._capture(None, amount=amount, currency=currency, order_id=None, status="COMPLETED")
        paid = self._money(amount, currency)
        invoice.update(
            status="PAID", payments={"paid_amount": paid, "transactions": [{"payment_id": capture["id"], "amount": paid}]}
        )
        return self._event("INVOICING.INVOICE.PAID", {"invoice": invoice})

    def fail_subscription(
        self, failure, *, amount, currency, subscription_id=None, status=None, method="card", email=None, phone=None
    ):
        subscription = {
            "id": subscription_id or f"I-{self._id()[:12]}",
            "status": (status or "active").upper(),
            "subscriber": {"email_address": email},
            "billing_info": {
                "outstanding_balance": self._money(amount, currency),
                "failed_payments_count": 1,
                "last_failed_payment": {
                    "amount": self._money(amount, currency),
                    "reason_code": self._SUBSCRIPTION_CODES.get(failure.reason, "PAYER_CANNOT_PAY"),
                },
            },
        }
        self.subscriptions[subscription["id"]] = subscription
        return self._event("BILLING.SUBSCRIPTION.PAYMENT.FAILED", subscription)

    def charge_subscription(self, subscription_id, *, amount, currency, payment_id=None):
        subscription = self.subscriptions.setdefault(subscription_id, {"id": subscription_id})
        subscription["status"] = "ACTIVE"
        subscription["billing_info"] = {
            "outstanding_balance": self._money(0, currency),
            "failed_payments_count": 0,
            "last_payment": {"amount": self._money(amount, currency)},
        }
        sale = {
            "id": payment_id or self._id(),
            "state": "completed",
            "amount": {"total": self._money(amount, currency)["value"], "currency": currency},
            "billing_agreement_id": subscription_id,
        }
        return self._event("PAYMENT.SALE.COMPLETED", sale)
