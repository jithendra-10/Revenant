"""Payment Link creation (spec section 21 / FR-13).

Amount is always derived from the case's authoritative amount, never from a
request body or LLM output. Exactly one active link per case is enforced by
the Safety Gate before this is called.
"""
import time

from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import RecoveryCase
from app.db.repositories import record_action
from app.providers.base import PaymentLink, PaymentProvider


def create_recovery_link(
    db: Session, case: RecoveryCase, *, provider: PaymentProvider, settings: Settings
) -> PaymentLink:
    link = provider.create_payment_link(
        amount=case.amount,
        currency=case.currency,
        description="Complete your payment",
        expires_at=int(time.time()) + settings.default_link_expiry_hours * 3600,
        case_id=case.id,
        idempotency_key=f"{case.id}-{case.attempt_count}",
    )
    case.active_payment_link_id = link.id
    db.flush()
    record_action(
        db,
        case_id=case.id,
        action_type="CREATE_PAYMENT_LINK",
        status="created",
        external_ref=link.id,
        payload={"amount": case.amount, "currency": case.currency},
        result={"id": link.id, "url": link.url, "expires_at": link.expires_at},
    )
    return link


def hours_left(link: PaymentLink) -> int | None:
    """What to tell the customer. None if the link does not expire."""
    return None if link.expires_at is None else max(round((link.expires_at - time.time()) / 3600), 1)
