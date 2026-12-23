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

from app.domain.money import decimals, to_minor
from app.providers.base import DisputeState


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


def _card_digits(card: str) -> tuple[str, str]:
    """First six and last four digits for a made-up card, always the same ones."""
    number = f"{int(hashlib.sha256(card.encode()).hexdigest(), 16) % 10**10:010d}"
    return number[:6], number[6:]


def _new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:14]


class LinkClosedError(Exception):
    """A customer tried to pay a link that was cancelled or already paid."""


class SimulatedProvider(ABC):
    default_currency = "USD"

    def __init__(self, secret: str):
        self.secret = secret
        self.payments: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.subscriptions: dict[str, dict] = {}
        self.links: dict[str, dict] = {}
        self.refunds: dict[str, dict] = {}
        self.disputes: dict[str, dict] = {}
        self.started_at = time.time()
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
        card: str | None = None,
    ) -> Webhook: ...  # fmt: skip

    @abstractmethod
    def pay(
        self, *, amount: int, currency: str, payment_id: str | None = None, order_id: str | None = None,
        case_id: str | None = None, email: str | None = None,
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

    @abstractmethod
    def stop_subscription(self, subscription_id: str, *, cancelled: bool = False) -> Webhook:
        """The provider gives up charging, or the subscription is cancelled."""

    @abstractmethod
    def refund(self, payment_id: str, *, amount: int, currency: str) -> Webhook: ...

    @abstractmethod
    def fail_refund(self, refund_id: str) -> Webhook: ...

    @abstractmethod
    def dispute(
        self, payment_id: str, state: DisputeState, *, amount: int, currency: str, dispute_id: str | None = None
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
            case ("GET", "payment_links"):
                wanted = request.url.params.get("reference_id")
                return 200, {"payment_links": [x for x in self.links.values() if x.get("reference_id") == wanted]}
            case ("GET", "payment_links", link_id) if link_id in self.links:
                return 200, self.links[link_id]
            case ("POST", "payment_links", link_id, "cancel") if link_id in self.links:
                if self.links[link_id]["status"] != "created":
                    return 400, {"error": {"code": "BAD_REQUEST_ERROR", "description": "Payment link is not open"}}
                self.links[link_id]["status"] = "cancelled"
                return 200, self.links[link_id]
            case ("GET", "disputes"):
                return 200, {"items": list(self.disputes.values()), "has_more": False}
            case ("POST", "payment_links"):
                if any(x.get("reference_id") == body["reference_id"] for x in self.links.values()):
                    return 400, {"error": {"code": "BAD_REQUEST_ERROR", "description": "reference_id already exists"}}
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
        self, failure, *, amount, currency, payment_id=None, order_id=None, method="upi", email=None, phone=None,
        card=None,
    ):
        details = {}
        if card and method == "upi":
            details = {"vpa": f"{card}@upi"}
        elif card:
            first, last = _card_digits(card)
            details = {"card": {"id": _new_id("card_"), "iin": first, "last4": last, "network": "Visa"}}
        paid_since = self.payments.get(payment_id)  # a late webhook for a payment that has gone through
        payment = self._failed_payment(
            failure, payment_id=payment_id, order_id=order_id, amount=amount, currency=currency, method=method,
            email=email, contact=phone, **details,
        )  # fmt: skip
        if paid_since:
            self.payments[payment_id] = paid_since
        return self._event("payment.failed", payment=payment)

    def pay(self, *, amount, currency, payment_id=None, order_id=None, case_id=None, email=None):
        order_id = order_id or self.payments.get(payment_id, {}).get("order_id")
        if order_id in self.orders:
            self.orders[order_id]["status"] = "paid"
        payment = self._payment(
            payment_id, amount=amount, currency=currency, order_id=order_id, email=email,
            notes={"case_id": case_id} if case_id else [],
        )  # fmt: skip
        return self._event("payment.captured", payment=payment)

    def pay_link(self, link_id, *, amount, currency, case_id):
        link = self.links.setdefault(link_id, {"id": link_id, "status": "created", "amount": amount})
        if link["status"] != "created":
            raise LinkClosedError(link["status"])
        payment = self._payment(amount=amount, currency=currency, order_id=_new_id("order_"))
        link.update(status="paid", notes={"case_id": case_id}, payments=[{"payment_id": payment["id"]}])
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
        halted = subscription["status"] == "halted"
        event_type = "subscription.halted" if halted else "subscription.pending"
        return self._event(event_type, subscription=subscription, payment=payment)

    def stop_subscription(self, subscription_id, *, cancelled=False):
        status = "cancelled" if cancelled else "halted"
        self.subscriptions[subscription_id]["status"] = status
        return self._event(f"subscription.{status}", subscription=self.subscriptions[subscription_id])

    def refund(self, payment_id, *, amount, currency):
        payment = self.payments[payment_id]
        payment["amount_refunded"] = payment.get("amount_refunded", 0) + amount
        if payment["amount_refunded"] >= payment["amount"]:
            payment["status"] = "refunded"
        refund = {"id": _new_id("rfnd_"), "payment_id": payment_id, "amount": amount, "currency": currency,
                  "status": "processed"}  # fmt: skip
        self.refunds[refund["id"]] = refund
        return self._event("refund.processed", refund=refund, payment=payment)

    def fail_refund(self, refund_id):
        refund = self.refunds[refund_id]
        refund["status"] = "failed"
        payment = self.payments[refund["payment_id"]]
        payment["amount_refunded"] -= refund["amount"]
        payment["status"] = "captured"
        return self._event("refund.failed", refund=refund, payment=payment)

    def dispute(self, payment_id, state, *, amount, currency, dispute_id=None):
        dispute = {
            "id": dispute_id or _new_id("disp_"), "payment_id": payment_id, "amount": amount, "currency": currency,
            "amount_deducted": amount if state == DisputeState.LOST else 0,
            "phase": "retrieval" if state == DisputeState.INQUIRY else "chargeback",
            "status": state.value.lower() if state != DisputeState.INQUIRY else "open",
        }  # fmt: skip
        self.disputes[dispute["id"]] = dispute
        ended = state not in {DisputeState.OPEN, DisputeState.INQUIRY}
        event_type = f"payment.dispute.{state.value.lower() if ended else 'created'}"
        return self._event(event_type, dispute=dispute, payment=self.payments[payment_id])

    def charge_subscription(self, subscription_id, *, amount, currency, payment_id=None):
        subscription = self.subscriptions.setdefault(subscription_id, {"id": subscription_id})
        subscription["status"] = "active"
        payment = self._payment(payment_id, amount=amount, currency=currency, method="card")
        for invoice in self.invoices.values():
            if invoice["subscription_id"] == subscription_id:
                invoice.update(status="paid", payment_id=payment["id"])
                payment["invoice_id"] = invoice["id"]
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
        self._sessions_by_key: dict[str, tuple[dict, dict]] = {}

    def _answer(self, request, path, body):
        params = request.url.params
        match (request.method, *path[1:]):
            case ("GET", "payment_intents", payment_id) if payment_id in self.payments:
                refunded = sum(
                    r["amount"]
                    for r in self.refunds.values()
                    if r["payment_intent"] == payment_id and r["status"] == "succeeded"
                )
                charge = {"id": f"ch_{payment_id}", "amount_refunded": refunded}
                return 200, {**self.payments[payment_id], "latest_charge": charge}
            case ("GET", "disputes"):
                wanted = params.get("payment_intent")
                return 200, {"data": [d for d in self.disputes.values() if d["payment_intent"] == wanted]}
            case ("GET", "invoices", invoice_id) if invoice_id in self.invoices:
                return 200, self.invoices[invoice_id]
            case ("POST", "checkout", "sessions", session_id, "expire") if session_id in self.orders:
                if self.orders[session_id]["status"] != "open":
                    return 400, {"error": {"type": "invalid_request_error"}}
                self.orders[session_id]["status"] = "expired"
                return 200, self.orders[session_id]
            case ("GET", "checkout", "sessions", session_id) if session_id in self.orders:
                return 200, self.orders[session_id]
            case ("GET", "subscriptions", subscription_id) if subscription_id in self.subscriptions:
                subscription = self.subscriptions[subscription_id]
                return 200, {**subscription, "latest_invoice": self.invoices[subscription["latest_invoice"]]}
            case ("GET", "invoice_payments"):
                items = []
                for invoice in self.invoices.values():
                    intent = invoice["_intent"]
                    if not intent:
                        continue
                    if params.get("status") == "paid" and self.payments[intent]["status"] != "succeeded":
                        continue
                    if params.get("invoice") == invoice["id"]:
                        items.append({"payment": {"type": "payment_intent", "payment_intent": self.payments[intent]}})
                    elif params.get("payment[payment_intent]") == intent:
                        items.append({"invoice": invoice, "payment": {"payment_intent": intent}})
                return 200, {"object": "list", "data": items}
            case ("POST", "invoices", invoice_id, "pay") if invoice_id in self.invoices:
                if self.invoices[invoice_id]["status"] != "open":
                    return 400, {"error": {"type": "invalid_request_error"}}
                if isinstance(body, dict) and body.get("paid_out_of_band") == "true":
                    self.invoices[invoice_id].update(status="paid", amount_remaining=0, _intent=None)
                    return 200, self.invoices[invoice_id]
                if self.declines_next_retry:
                    error = {"type": "card_error", "code": "card_declined", "decline_code": "insufficient_funds"}
                    return 402, {"error": error}
                return 200, self.invoices[invoice_id]
            case ("POST", "checkout", "sessions"):
                key = request.headers["idempotency-key"]
                if key in self._sessions_by_key:
                    first, session = self._sessions_by_key[key]
                    if first != body:  # as the real one does
                        return 400, {"error": {"type": "idempotency_error"}}
                    return 200, session
                session = self._session(
                    amount=int(body["line_items[0][price_data][unit_amount]"]),
                    currency=body["line_items[0][price_data][currency]"],
                    case_id=body.get("payment_intent_data[metadata][case_id]"),
                    expires_at=int(body.get("expires_at") or time.time() + 86400),
                )
                self._sessions_by_key[key] = (body, session)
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
            {
                "id": _new_id("evt_"), "object": "event", "type": event_type, "created": int(time.time()),
                "data": {"object": public},
            }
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

    def _failed_intent(self, failure: SimulatedFailure, payment_id=None, *, method="card", email=None, phone=None, card=None, **f):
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
                "payment_method": {
                    "type": "card",
                    "billing_details": {"email": email, "phone": phone},
                    "card": {"fingerprint": hashlib.sha256(card.encode()).hexdigest()[:16]} if card else {},
                },
            },
            **f,
        )

    def fail_payment(
        self, failure, *, amount, currency, payment_id=None, order_id=None, method="card", email=None, phone=None,
        card=None,
    ):
        paid_since = self.payments.get(payment_id)
        intent = self._failed_intent(
            failure, payment_id, amount=amount, currency=currency, email=email, phone=phone, card=card
        )
        if paid_since:
            self.payments[payment_id] = paid_since
        if order_id in self.orders:
            self.orders[order_id]["payment_intent"] = intent["id"]
        return self._event("payment_intent.payment_failed", intent)

    def pay(self, *, amount, currency, payment_id=None, order_id=None, case_id=None, email=None):
        metadata = {"case_id": case_id} if case_id else {}
        intent = self._intent(payment_id, amount=amount, currency=currency, metadata=metadata, receipt_email=email)
        if order_id in self.orders:
            session = self.orders[order_id]
            session.update(status="complete", payment_status="paid", payment_intent=intent["id"])
            return self._event("checkout.session.completed", session)
        return self._event("payment_intent.succeeded", intent)

    def pay_link(self, link_id, *, amount, currency, case_id):
        if link_id not in self.orders:
            self._session(amount=amount, currency=currency, case_id=case_id, expires_at=0, session_id=link_id)
        if self.orders[link_id]["status"] != "open":
            raise LinkClosedError(self.orders[link_id]["status"])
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

    def stop_subscription(self, subscription_id, *, cancelled=False):
        subscription = self.subscriptions[subscription_id]
        subscription["status"] = "canceled" if cancelled else "unpaid"
        return self._event(f"customer.subscription.{'deleted' if cancelled else 'updated'}", subscription)

    def refund(self, payment_id, *, amount, currency):
        refund = {
            "id": _new_id("re_"), "object": "refund", "payment_intent": payment_id, "amount": amount,
            "currency": currency.lower(), "status": "succeeded",
        }  # fmt: skip
        self.refunds[refund["id"]] = refund
        return self._event("refund.created", refund)

    def fail_refund(self, refund_id):
        self.refunds[refund_id]["status"] = "failed"
        return self._event("refund.failed", self.refunds[refund_id])

    _DISPUTES = {
        DisputeState.INQUIRY: ("created", "warning_needs_response"),
        DisputeState.OPEN: ("created", "needs_response"),
        DisputeState.WON: ("closed", "won"),
        DisputeState.LOST: ("closed", "lost"),
        DisputeState.CLOSED: ("closed", "warning_closed"),
    }

    def dispute(self, payment_id, state, *, amount, currency, dispute_id=None):
        event_type, status = self._DISPUTES[state]
        dispute = {
            "id": dispute_id or _new_id("du_"), "object": "dispute", "payment_intent": payment_id, "amount": amount,
            "currency": currency.lower(), "status": status,
        }  # fmt: skip
        self.disputes[dispute["id"]] = dispute
        return self._event(f"charge.dispute.{event_type}", dispute)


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
        self.sales: dict[str, dict] = {}

    def _answer(self, request, path, body):
        match (request.method, *path):
            case ("GET", "v1", "payments", "sale", sale_id) if sale_id in self.sales:
                return 200, self.sales[sale_id]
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
            case ("PATCH", "v1", "billing", "subscriptions", subscription_id) if subscription_id in self.subscriptions:
                [change] = body
                if (change["op"], change["path"]) != ("replace", "/billing_info/outstanding_balance"):
                    return 422, {"name": "UNPROCESSABLE_ENTITY"}
                self.subscriptions[subscription_id]["billing_info"]["outstanding_balance"] = change["value"]
                return 204, {}
            case ("GET", "v1", "customer", "disputes"):
                wanted = request.url.params.get("disputed_transaction_id")
                found = [d for d in self.disputes.values() if self._disputed(d) == wanted]
                return 200, {"items": [{k: v for k, v in d.items() if k != "dispute_outcome"} for d in found]}
            case ("GET", "v1", "customer", "disputes", dispute_id) if dispute_id in self.disputes:
                return 200, self.disputes[dispute_id]
            case ("GET", "v2", "invoicing", "invoices", invoice_id) if invoice_id in self.links:
                return 200, self.links[invoice_id]
            case ("POST", "v2", "invoicing", "invoices", invoice_id, "cancel") if invoice_id in self.links:
                if self.links[invoice_id]["status"] != "UNPAID":
                    return 422, {"name": "UNPROCESSABLE_ENTITY"}
                self.links[invoice_id]["status"] = "CANCELLED"
                return 204, {}
            case ("POST", "v2", "invoicing", "search-invoices"):
                found = [x for x in self.links.values() if x["detail"].get("invoice_number") == body["invoice_number"]]
                return 200, {"items": [{"id": x["id"], "status": x["status"]} for x in found]}
            case ("POST", "v2", "invoicing", "invoices") if any(
                x["detail"].get("invoice_number") == body["detail"]["invoice_number"] for x in self.links.values()
            ):
                return 422, {"details": [{"issue": "DUPLICATE_INVOICE_NUMBER"}]}
            case ("POST", "v2", "invoicing", "invoices"):
                invoice = {"id": f"INV2-{self._id()}", "status": "DRAFT", **body}
                self.links[invoice["id"]] = invoice
                return 201, invoice
            case ("POST", "v2", "invoicing", "invoices", invoice_id, "send") if invoice_id in self.links:
                self.links[invoice_id]["status"] = "UNPAID"
                href = f"https://www.sandbox.paypal.com/invoice/p/simulated#{invoice_id}"
                self.links[invoice_id]["detail"]["metadata"] = {"recipient_view_url": href}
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
        body = json.dumps(
            {
                "id": f"WH-{self._id()}",
                "create_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "event_type": event_type,
                "resource": resource,
            }
        ).encode()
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
        self, failure, *, amount, currency, payment_id=None, order_id=None, method="card", email=None, phone=None,
        card=None,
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

    def pay(self, *, amount, currency, payment_id=None, order_id=None, case_id=None, email=None):
        capture = self._capture(payment_id, amount=amount, currency=currency, order_id=order_id, status="COMPLETED")
        return self._event("PAYMENT.CAPTURE.COMPLETED", capture)

    def pay_link(self, link_id, *, amount, currency, case_id):
        invoice = self.links.setdefault(
            link_id, {"id": link_id, "status": "UNPAID", "detail": {"reference": case_id}}
        )
        if invoice["status"] != "UNPAID":
            raise LinkClosedError(invoice["status"])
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
        self.sales[sale["id"]] = sale
        return self._event("PAYMENT.SALE.COMPLETED", sale)

    def stop_subscription(self, subscription_id, *, cancelled=False):
        status = "CANCELLED" if cancelled else "SUSPENDED"
        self.subscriptions[subscription_id]["status"] = status
        return self._event(f"BILLING.SUBSCRIPTION.{status}", self.subscriptions[subscription_id])

    def refund(self, payment_id, *, amount, currency):
        money = self._money(amount, currency)
        refund = {"id": self._id(), "payment": payment_id, "minor": amount}
        self.refunds[refund["id"]] = refund
        payment = self.sales.get(payment_id) or self.payments[payment_id]
        taken_back = sum(r["minor"] for r in self.refunds.values() if r["payment"] == payment_id)
        total = payment["amount"].get("total") or payment["amount"]["value"]
        status = "REFUNDED" if taken_back >= to_minor(total, currency) else "PARTIALLY_REFUNDED"
        if payment_id in self.sales:
            payment["state"] = status.lower()
            amount_v1 = {"total": money["value"], "currency": currency}
            resource = {"id": refund["id"], "sale_id": payment_id, "state": "completed", "amount": amount_v1}
            return self._event("PAYMENT.SALE.REFUNDED", resource)
        payment["status"] = status
        return self._event("PAYMENT.CAPTURE.REFUNDED", self._refund_resource(refund, money, "COMPLETED"))

    def _refund_resource(self, refund: dict, money: dict, status: str) -> dict:
        base = "https://api-m.paypal.com/v2/payments"
        return {
            "id": refund["id"],
            "amount": money,
            "status": status,
            "links": [
                {"rel": "self", "method": "GET", "href": f"{base}/refunds/{refund['id']}"},
                {"rel": "up", "method": "GET", "href": f"{base}/captures/{refund['payment']}"},
            ],
        }

    def fail_refund(self, refund_id):
        refund = self.refunds.pop(refund_id)
        payment = self.payments[refund["payment"]]
        payment["status"] = "COMPLETED"
        money = self._money(refund["minor"], payment["amount"]["currency_code"])
        return self._event("PAYMENT.REFUND.FAILED", self._refund_resource(refund, money, "FAILED"))

    _OUTCOMES = {
        DisputeState.WON: "RESOLVED_SELLER_FAVOUR",
        DisputeState.LOST: "RESOLVED_BUYER_FAVOUR",
        DisputeState.CLOSED: "CANCELED_BY_BUYER",
    }

    @staticmethod
    def _disputed(dispute: dict) -> str:
        return dispute["disputed_transactions"][0]["seller_transaction_id"]

    def dispute(self, payment_id, state, *, amount, currency, dispute_id=None):
        ended = state in self._OUTCOMES
        dispute = {
            "dispute_id": dispute_id or f"PP-D-{self._id()[:6]}",
            "disputed_transactions": [{"seller_transaction_id": payment_id}],
            "dispute_amount": self._money(amount, currency),
            "dispute_life_cycle_stage": "INQUIRY" if state == DisputeState.INQUIRY else "CHARGEBACK",
            "status": "RESOLVED" if ended else "OPEN",
        }
        if ended:
            dispute["dispute_outcome"] = {"outcome_code": self._OUTCOMES[state]}
        self.disputes[dispute["dispute_id"]] = dispute
        return self._event(f"CUSTOMER.DISPUTE.{'RESOLVED' if ended else 'CREATED'}", dispute)
