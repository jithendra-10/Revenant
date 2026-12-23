"""Payment Link creation (spec section 21 / FR-13).

Amount is always derived from the case's authoritative amount, never from a
request body or LLM output. Exactly one active link per case is enforced by
the Safety Gate before this is called.
"""
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import RecoveryCase
from app.db.repositories import record_action
from app.services.razorpay_gateway import RazorpayGateway, default_link_expiry_epoch


def create_recovery_link(
    db: Session, case: RecoveryCase, *, gateway: RazorpayGateway, settings: Settings
) -> dict:
    expire_by = default_link_expiry_epoch(settings.default_link_expiry_hours)
    link = gateway.create_payment_link(
        amount=case.amount,
        currency=case.currency,
        description=f"Revenant recovery - case {case.id}",
        expire_by=expire_by,
        notes={"case_id": case.id, "pipeline": case.pipeline},
    )
    case.active_payment_link_id = link["id"]
    db.flush()
    record_action(
        db,
        case_id=case.id,
        action_type="CREATE_PAYMENT_LINK",
        status="created",
        external_ref=link["id"],
        payload={"amount": case.amount, "currency": case.currency},
        result=link,
    )
    return link
