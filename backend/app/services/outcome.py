"""Outcome observation (FR-14). A verified `payment.captured` /
`subscription.charged` event is the only thing that can mark a case
RECOVERED -- never a link-created or email-sent event.
"""
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import record_audit, record_ledger_entry, transition_case
from app.domain.enums import AuditEventType, CaseStatus, PipelineType, TERMINAL_STATUSES
from app.domain.state_machine import IllegalTransitionError

logger = logging.getLogger(__name__)


def handle_payment_captured(db: Session, *, entity: dict) -> str | None:
    payment_data = (entity.get("payment") or {}).get("entity") or {}
    payment_id = payment_data.get("id")
    if not payment_id:
        return None

    case = db.scalar(select(RecoveryCase).where(RecoveryCase.payment_id == payment_id))

    if case is None:
        # Pipeline B cases are keyed by order_id (no payment_id exists until
        # the customer actually pays), so a captured payment for a tracked
        # order's Payment Link only ever surfaces here, not by payment_id.
        order_id = payment_data.get("order_id")
        if order_id:
            case = db.scalar(select(RecoveryCase).where(RecoveryCase.order_id == order_id))

    if case is None:
        # Every Payment Link we create tags notes.case_id (see
        # services/payment_links.py); Razorpay echoes notes back on the
        # payment. This is the only reliable match for a Pipeline C
        # CREATE_PAYMENT_LINK payment, which has neither an order_id nor a
        # pre-known payment_id.
        notes_case_id = (payment_data.get("notes") or {}).get("case_id")
        if notes_case_id:
            case = db.get(RecoveryCase, notes_case_id)

    if case is None:
        logger.info("payment.captured for unknown payment_id=%s; no matching case", payment_id)
        return None

    if case.payment_id != payment_id:
        case.payment_id = payment_id
        db.flush()

    record_audit(
        db, case_id=case.id, event_type=AuditEventType.PAYMENT_CAPTURED, metadata={"payment_id": payment_id}
    )

    if case.status in {s.value for s in TERMINAL_STATUSES}:
        return case.id  # already terminal; idempotent no-op

    try:
        transition_case(db, case, CaseStatus.RECOVERED)
    except IllegalTransitionError:
        # Out-of-order webhook (e.g. captured arrives before ACTION_EXECUTED):
        # a verified payment is always authoritative over pipeline stage.
        case.status = CaseStatus.RECOVERED.value
        db.flush()

    case.active_payment_link_id = None
    db.flush()

    record_ledger_entry(
        db,
        case_id=case.id,
        payment_id=payment_id,
        pipeline=case.pipeline,
        original_amount=case.amount,
        recovered_amount=payment_data.get("amount", case.amount),
        currency=payment_data.get("currency", case.currency),
        action=case.recommended_action,
        demo_data=case.demo_data,
    )
    return case.id


def handle_subscription_charged(db: Session, *, entity: dict) -> str | None:
    """Pipeline C: a mandate retry (or the underlying subscription) finally
    succeeded. Only ever transitions MANDATE_FAILURE cases -- never RECOVERED,
    which is reserved for Pipeline A/B's one-time-payment outcome."""
    subscription_data = (entity.get("subscription") or {}).get("entity") or {}
    payment_data = (entity.get("payment") or {}).get("entity") or {}
    subscription_id = subscription_data.get("id")
    if not subscription_id:
        return None

    case = db.scalar(
        select(RecoveryCase).where(
            RecoveryCase.subscription_id == subscription_id,
            RecoveryCase.pipeline == PipelineType.MANDATE_FAILURE.value,
        )
    )
    if case is None:
        logger.info("subscription.charged for unknown subscription_id=%s; no matching case", subscription_id)
        return None

    payment_id = payment_data.get("id")
    if payment_id and case.payment_id != payment_id:
        case.payment_id = payment_id
        db.flush()

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.PAYMENT_CAPTURED,
        metadata={"subscription_id": subscription_id, "payment_id": payment_id},
    )

    if case.status in {s.value for s in TERMINAL_STATUSES}:
        return case.id  # already terminal; idempotent no-op

    try:
        transition_case(db, case, CaseStatus.MANDATE_RECOVERED)
    except IllegalTransitionError:
        case.status = CaseStatus.MANDATE_RECOVERED.value
        db.flush()

    case.active_payment_link_id = None
    db.flush()

    record_ledger_entry(
        db,
        case_id=case.id,
        payment_id=payment_id,
        pipeline=case.pipeline,
        original_amount=case.amount,
        recovered_amount=payment_data.get("amount", case.amount),
        currency=payment_data.get("currency", case.currency),
        action=case.recommended_action,
        demo_data=case.demo_data,
    )
    return case.id

