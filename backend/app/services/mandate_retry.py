"""Mandate retry execution (spec section 21 backend / FR-7).

Only ever runs after the Safety Gate has already confirmed the subscription
is not cancelled/expired. Not every provider lets us retry: the result says
whether the charge was requested, declined, or left to the provider.
"""
from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import record_action
from app.providers.base import PaymentProvider


def retry_mandate(db: Session, case: RecoveryCase, *, provider: PaymentProvider) -> dict:
    retry = provider.retry_subscription(
        case.subscription_id, max_amount=case.amount, idempotency_key=f"retry-{case.id}-{case.attempt_count}"
    )
    result = {"status": retry.status, "reason": retry.reason}
    record_action(
        db,
        case_id=case.id,
        action_type="RETRY_MANDATE",
        status=retry.status,
        external_ref=case.subscription_id,
        result=result,
    )
    return result
