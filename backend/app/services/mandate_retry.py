"""Mandate retry execution (spec section 21 backend / FR-7).

Must use the Razorpay subscription API only, and only ever runs after the
Safety Gate has already confirmed the subscription is not cancelled/expired.
"""
from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import record_action
from app.services.razorpay_gateway import RazorpayGateway


def retry_mandate(db: Session, case: RecoveryCase, *, gateway: RazorpayGateway) -> dict:
    result = gateway.retry_subscription(case.subscription_id)
    record_action(
        db,
        case_id=case.id,
        action_type="RETRY_MANDATE",
        status=result.get("status", "retry_initiated"),
        external_ref=case.subscription_id,
        result=result,
    )
    return result
