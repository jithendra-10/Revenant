"""Context enrichment (FR-4). Always re-fetches authoritative provider state
immediately before any recommendation or action -- cached data is never
trusted for the already-paid check.
"""
from dataclasses import dataclass

from app.providers.base import (
    OrderRecord,
    PaymentProvider,
    PaymentRecord,
    PaymentStatus,
    SubscriptionRecord,
    SubscriptionStatus,
)


@dataclass
class EnrichedContext:
    payment: PaymentRecord | None
    order: OrderRecord | None
    already_paid: bool
    prior_attempts: int
    customer_prior_success_count: int


def enrich_payment_failure(
    provider: PaymentProvider, *, payment_id: str | None, order_id: str | None
) -> EnrichedContext:
    payment = provider.fetch_payment(payment_id) if payment_id else None
    order = provider.fetch_order(order_id) if order_id else None

    # P0 simplification: no persistent customer-history store yet: prior
    # attempts/success counts default to conservative neutral values.
    return EnrichedContext(
        payment=payment,
        order=order,
        already_paid=is_captured(payment) or bool(order and order.paid),
        prior_attempts=0,
        customer_prior_success_count=0,
    )


def is_captured(payment: PaymentRecord | None) -> bool:
    return bool(payment and payment.status == PaymentStatus.CAPTURED)


@dataclass
class AbandonmentContext:
    order: OrderRecord | None
    already_paid: bool
    failed_payment: PaymentRecord | None


def enrich_checkout_abandonment(provider: PaymentProvider, *, order_id: str) -> AbandonmentContext:
    """Re-fetch the order and check whether it's already paid or already has
    a failed payment attempt (in which case Pipeline A should own it, not
    Pipeline B -- spec section 7.3, FR-6).
    """
    order = provider.fetch_order(order_id)
    already_paid = bool(order and order.paid)

    failed_payment = None
    if not already_paid:
        for payment in provider.find_payments_for_order(order_id):
            if payment.status == PaymentStatus.FAILED:
                failed_payment = payment
                break

    return AbandonmentContext(order=order, already_paid=already_paid, failed_payment=failed_payment)


# Statuses where the subscription itself is over -- retrying or linking is
# pointless, spec section 10: "Never retry cancelled or expired subscriptions."
MANDATE_INELIGIBLE_STATUSES = {SubscriptionStatus.CANCELLED, SubscriptionStatus.EXPIRED}


@dataclass
class MandateContext:
    subscription: SubscriptionRecord | None
    already_recovered: bool
    ineligible: bool


def enrich_mandate_failure(provider: PaymentProvider, *, subscription_id: str | None) -> MandateContext:
    subscription = provider.fetch_subscription(subscription_id) if subscription_id else None
    return MandateContext(
        subscription=subscription,
        already_recovered=bool(subscription and subscription.last_charge_paid),
        ineligible=bool(subscription and subscription.status in MANDATE_INELIGIBLE_STATUSES),
    )
