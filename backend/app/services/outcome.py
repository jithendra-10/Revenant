"""Outcome observation (FR-14). A verified payment is the only thing that can
mark a case RECOVERED -- never a link-created or email-sent event.
"""
import logging

from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import (
    find_case_for_payment,
    find_open_mandate_case,
    record_audit,
    record_ledger_entry,
    transition_case,
)
from app.domain.enums import TERMINAL_STATUSES, AuditEventType, CaseStatus
from app.domain.state_machine import IllegalTransitionError
from app.providers.base import PaymentEvent

logger = logging.getLogger(__name__)


def handle_payment_captured(db: Session, event: PaymentEvent, *, verified_by: str | None = None) -> str | None:
    """`verified_by` says how we know; the default is the provider's webhook."""
    case = find_case_for_payment(db, event)
    if case is None:
        logger.info("%s payment %s has no matching case", event.provider, event.payment_id)
        return None
    _mark_paid(db, case, event, CaseStatus.RECOVERED, verified_by)
    return case.id


def handle_subscription_charged(db: Session, event: PaymentEvent, *, verified_by: str | None = None) -> str | None:
    """Pipeline C: a mandate retry (or the underlying subscription) finally
    succeeded. Only ever transitions MANDATE_FAILURE cases -- never RECOVERED,
    which is reserved for a one-time payment."""
    case = find_open_mandate_case(db, event) if event.subscription_id else None
    if case is None:
        logger.info("%s subscription %s has no open case", event.provider, event.subscription_id)
        return None
    _mark_paid(db, case, event, CaseStatus.MANDATE_RECOVERED, verified_by)
    return case.id


def _mark_paid(
    db: Session, case: RecoveryCase, event: PaymentEvent, status: CaseStatus, verified_by: str | None
) -> None:
    if event.payment_id:
        case.payment_id = event.payment_id
    db.flush()
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.PAYMENT_CAPTURED,
        metadata={"payment_id": event.payment_id, "subscription_id": event.subscription_id},
    )

    if case.status in {s.value for s in TERMINAL_STATUSES}:
        return  # already terminal; idempotent no-op

    try:
        transition_case(db, case, status)
    except IllegalTransitionError:
        # Out-of-order webhook (e.g. captured arrives before ACTION_EXECUTED):
        # a verified payment is always authoritative over pipeline stage.
        case.status = status.value

    case.active_payment_link_id = None
    db.flush()

    record_ledger_entry(
        db,
        case_id=case.id,
        provider=case.provider,
        payment_id=event.payment_id,
        pipeline=case.pipeline,
        original_amount=case.amount,
        recovered_amount=case.amount if event.amount is None else event.amount,
        currency=event.currency or case.currency,
        verified_by=verified_by or f"{case.provider}_webhook",
        action=case.recommended_action,
        demo_data=case.demo_data,
    )
