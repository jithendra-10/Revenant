"""Razorpay integration behind a single interface (spec section 19).

`MockRazorpayGateway` backs DEMO_MODE and is used by default so the demo
cannot be broken by network/API flakiness. `LiveRazorpayGateway` talks to
real Razorpay Test Mode. Both return the same shape so callers (enrichment,
safety gate, action executors) never branch on which one is active.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import Settings, get_settings


class RazorpayGateway(ABC):
    @abstractmethod
    def fetch_payment(self, payment_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def fetch_order(self, order_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def create_order(self, *, amount: int, currency: str, receipt: str, notes: dict) -> dict[str, Any]: ...

    @abstractmethod
    def find_payments_for_order(self, order_id: str) -> list[dict[str, Any]]:
        """All payment attempts (of any status) linked to this order."""
        ...

    @abstractmethod
    def fetch_subscription(self, subscription_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expire_by: int, notes: dict
    ) -> dict[str, Any]: ...

    @abstractmethod
    def retry_subscription(self, subscription_id: str) -> dict[str, Any]: ...

    @abstractmethod
    def mark_payment_captured(self, payment_id: str) -> None:
        """Demo/test helper: simulate a successful payment outcome."""
        ...

    @abstractmethod
    def mark_subscription_charged(self, subscription_id: str) -> None:
        """Demo/test helper: simulate a successful mandate retry/recharge."""
        ...


class MockRazorpayGateway(RazorpayGateway):
    """In-memory Razorpay simulation for DEMO_MODE. State is per-process,
    seeded lazily so any payment/order id "just works" unless explicitly
    marked captured via the demo endpoints.
    """

    def __init__(self) -> None:
        self._payments: dict[str, dict[str, Any]] = {}
        self._orders: dict[str, dict[str, Any]] = {}
        self._subscriptions: dict[str, dict[str, Any]] = {}
        self._links: dict[str, dict[str, Any]] = {}

    def seed_payment(self, payment_id: str, **fields: Any) -> dict[str, Any]:
        record = {
            "id": payment_id,
            "status": "failed",
            "amount": 480000,
            "currency": "INR",
            "order_id": None,
            "method": "upi",
            "error_code": "BAD_REQUEST_ERROR",
            "error_source": "customer",
            "error_step": "payment_authorization",
            "error_reason": "payment_failed",
            **fields,
        }
        self._payments[payment_id] = record
        return record

    def has_payment(self, payment_id: str) -> bool:
        return payment_id in self._payments

    def has_order(self, order_id: str) -> bool:
        return order_id in self._orders

    def has_subscription(self, subscription_id: str) -> bool:
        return subscription_id in self._subscriptions

    def seed_subscription(self, subscription_id: str, **fields: Any) -> dict[str, Any]:
        record = {
            "id": subscription_id,
            "status": "active",
            "plan_id": "plan_demo",
            "amount": 500000,
            "currency": "INR",
            "method": "card",
            "last_charge_status": "failed",
            **fields,
        }
        self._subscriptions[subscription_id] = record
        return record

    def seed_order(self, order_id: str, **fields: Any) -> dict[str, Any]:
        record = {
            "id": order_id,
            "status": "created",
            "amount": 480000,
            "currency": "INR",
            "created_at": int(time.time()),
            **fields,
        }
        self._orders[order_id] = record
        return record

    def fetch_payment(self, payment_id: str) -> dict[str, Any] | None:
        if payment_id not in self._payments:
            return self.seed_payment(payment_id)
        return self._payments[payment_id]

    def fetch_order(self, order_id: str) -> dict[str, Any] | None:
        if order_id not in self._orders:
            return self.seed_order(order_id)
        return self._orders[order_id]

    def create_order(self, *, amount: int, currency: str, receipt: str, notes: dict) -> dict[str, Any]:
        order_id = f"order_mock_{int(time.time() * 1000)}"
        return self.seed_order(order_id, amount=amount, currency=currency, receipt=receipt, notes=notes)

    def find_payments_for_order(self, order_id: str) -> list[dict[str, Any]]:
        return [p for p in self._payments.values() if p.get("order_id") == order_id]

    def fetch_subscription(self, subscription_id: str) -> dict[str, Any] | None:
        if subscription_id not in self._subscriptions:
            return self.seed_subscription(subscription_id)
        return self._subscriptions[subscription_id]

    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expire_by: int, notes: dict
    ) -> dict[str, Any]:
        link_id = f"plink_mock_{int(time.time() * 1000)}"
        link = {
            "id": link_id,
            "short_url": f"https://rzp.io/l/mock_{link_id[-8:]}",
            "amount": amount,
            "currency": currency,
            "status": "created",
            "expire_by": expire_by,
            "notes": notes,
        }
        self._links[link_id] = link
        return link

    def retry_subscription(self, subscription_id: str) -> dict[str, Any]:
        return {"id": subscription_id, "status": "retry_initiated"}

    def mark_payment_captured(self, payment_id: str) -> None:
        payment = self._payments.get(payment_id) or self.seed_payment(payment_id)
        payment["status"] = "captured"
        if payment.get("order_id"):
            order = self._orders.get(payment["order_id"])
            if order:
                order["status"] = "paid"

    def mark_subscription_charged(self, subscription_id: str) -> None:
        subscription = self._subscriptions.get(subscription_id) or self.seed_subscription(subscription_id)
        subscription["last_charge_status"] = "success"


class LiveRazorpayGateway(RazorpayGateway):
    """Thin wrapper over the razorpay-python SDK, Test Mode credentials."""

    def __init__(self, settings: Settings) -> None:
        import razorpay

        self._client = razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))

    def fetch_payment(self, payment_id: str) -> dict[str, Any] | None:
        return self._client.payment.fetch(payment_id)

    def fetch_order(self, order_id: str) -> dict[str, Any] | None:
        return self._client.order.fetch(order_id)

    def create_order(self, *, amount: int, currency: str, receipt: str, notes: dict) -> dict[str, Any]:
        return self._client.order.create(
            {"amount": amount, "currency": currency, "receipt": receipt, "notes": notes}
        )

    def find_payments_for_order(self, order_id: str) -> list[dict[str, Any]]:
        result = self._client.order.payments(order_id)
        return result.get("items", []) if isinstance(result, dict) else []

    def fetch_subscription(self, subscription_id: str) -> dict[str, Any] | None:
        return self._client.subscription.fetch(subscription_id)

    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expire_by: int, notes: dict
    ) -> dict[str, Any]:
        return self._client.payment_link.create(
            {
                "amount": amount,
                "currency": currency,
                "description": description,
                "expire_by": expire_by,
                "notes": notes,
            }
        )

    def retry_subscription(self, subscription_id: str) -> dict[str, Any]:
        return self._client.subscription.retry(subscription_id, {})

    def mark_payment_captured(self, payment_id: str) -> None:
        raise NotImplementedError("Live gateway cannot simulate outcomes; use Razorpay Test Mode UI.")

    def mark_subscription_charged(self, subscription_id: str) -> None:
        raise NotImplementedError("Live gateway cannot simulate outcomes; use Razorpay Test Mode UI.")


def default_link_expiry_epoch(hours: int) -> int:
    return int((datetime.now(timezone.utc) + timedelta(hours=hours)).timestamp())


_gateway_singleton: RazorpayGateway | None = None


def get_gateway() -> RazorpayGateway:
    global _gateway_singleton
    if _gateway_singleton is None:
        settings = get_settings()
        _gateway_singleton = (
            MockRazorpayGateway() if settings.demo_mode else LiveRazorpayGateway(settings)
        )
    return _gateway_singleton
