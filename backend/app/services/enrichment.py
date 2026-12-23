"""Context enrichment (FR-4). Always re-fetches authoritative Razorpay state
immediately before any recommendation or action -- cached data is never
trusted for the already-paid check.
"""
from dataclasses import dataclass
from typing import Any

from app.services.razorpay_gateway import RazorpayGateway


@dataclass
class EnrichedContext:
    payment: dict[str, Any] | None
    order: dict[str, Any] | None
    already_paid: bool
    prior_attempts: int
    customer_prior_success_count: int


def enrich_payment_failure(gateway: RazorpayGateway, *, payment_id: str | None, order_id: str | None) -> EnrichedContext:
    payment = gateway.fetch_payment(payment_id) if payment_id else None
    order = gateway.fetch_order(order_id) if order_id else None

    already_paid = False
    if payment and payment.get("status") == "captured":
        already_paid = True
    if order and order.get("status") == "paid":
        already_paid = True

    # P0 simplification: no persistent customer-history store yet: prior
    # attempts/success counts default to conservative neutral values.
    return EnrichedContext(
        payment=payment,
        order=order,
        already_paid=already_paid,
        prior_attempts=0,
        customer_prior_success_count=0,
    )


def recheck_authoritative_state(gateway: RazorpayGateway, *, payment_id: str | None) -> bool:
    """Return True if the payment is already captured, per the latest fetch."""
    if not payment_id:
        return False
    payment = gateway.fetch_payment(payment_id)
    return bool(payment and payment.get("status") == "captured")


@dataclass
class AbandonmentContext:
    order: dict[str, Any] | None
    already_paid: bool
    failed_payment: dict[str, Any] | None


def enrich_checkout_abandonment(gateway: RazorpayGateway, *, order_id: str) -> AbandonmentContext:
    """Re-fetch the order and check whether it's already paid or already has
    a failed payment attempt (in which case Pipeline A should own it, not
    Pipeline B -- spec section 7.3, FR-6).
    """
    order = gateway.fetch_order(order_id)
    already_paid = bool(order and order.get("status") == "paid")

    failed_payment = None
    if not already_paid:
        for payment in gateway.find_payments_for_order(order_id):
            if payment.get("status") == "failed":
                failed_payment = payment
                break

    return AbandonmentContext(order=order, already_paid=already_paid, failed_payment=failed_payment)


# Statuses where the subscription itself is over -- retrying or linking is
# pointless, spec section 10: "Never retry cancelled or expired subscriptions."
_MANDATE_INELIGIBLE_STATUSES = {"cancelled", "expired"}


@dataclass
class MandateContext:
    subscription: dict[str, Any] | None
    already_recovered: bool
    ineligible: bool


def enrich_mandate_failure(gateway: RazorpayGateway, *, subscription_id: str | None) -> MandateContext:
    subscription = gateway.fetch_subscription(subscription_id) if subscription_id else None
    status = (subscription or {}).get("status")

    already_recovered = bool(subscription and subscription.get("last_charge_status") == "success")
    ineligible = status in _MANDATE_INELIGIBLE_STATUSES

    return MandateContext(subscription=subscription, already_recovered=already_recovered, ineligible=ineligible)

