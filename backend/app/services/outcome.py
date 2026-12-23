"""What verified provider events do to a case and to the ledger (FR-14).

A verified payment is the only thing that can mark a case RECOVERED -- never a
link-created or email-sent event. Refunds and disputes take the money out of
the recovered total again; the case itself keeps its final status.
"""
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto import email_key
from app.db.models import Dispute, RecoveryCase, utcnow
from app.db.repositories import (
    find_case_for_payment,
    find_mandate_case_for_invoice,
    find_open_mandate_case,
    queue_action,
    record_audit,
    record_ledger_entry,
    transition_case,
    withdraw_link,
)
from app.domain.enums import (
    OPEN_STATUSES,
    TERMINAL_STATUSES,
    ActionType,
    AuditEventType,
    CaseStatus,
    PipelineType,
)
from app.domain.state_machine import can_transition
from app.providers.base import DisputeState, PaymentEvent, SubscriptionStatus
from app.providers.registry import get_provider
from app.services import books

logger = logging.getLogger(__name__)

_RECOVERED = {CaseStatus.RECOVERED.value, CaseStatus.MANDATE_RECOVERED.value}
_ENDED_DISPUTES = {DisputeState.WON.value, DisputeState.LOST.value, DisputeState.CLOSED.value}
# A lost dispute also stops us from writing to that customer again.
_PAUSING_DISPUTES = {DisputeState.INQUIRY.value, DisputeState.OPEN.value, DisputeState.LOST.value}


class NotReadyError(Exception):
    """An event arrived before the one it builds on. It is tried again later."""


def _is_open(case: RecoveryCase) -> bool:
    return CaseStatus(case.status) not in TERMINAL_STATUSES


def _verified_by(event: PaymentEvent, verified_by: str | None) -> str:
    return verified_by or f"{event.provider}_webhook"


# --- payments ----------------------------------------------------------------


def handle_payment_captured(db: Session, event: PaymentEvent, *, verified_by: str | None = None) -> str | None:
    """`verified_by` says how we know; the default is the provider's webhook."""
    case = find_case_for_payment(db, event)
    if case is None:
        logger.info("%s payment %s has no matching case", event.provider, event.payment_id)
        return None
    through_our_link = event.case_id == case.id
    if _is_open(case) or (through_our_link and case.status != CaseStatus.SUPPRESSED.value):
        # The second part is a customer who paid our link just as the case closed.
        if case.status not in _RECOVERED:
            _recover(db, case, event, CaseStatus.RECOVERED, verified_by, settle=through_our_link)
            return case.id
    if case.status in _RECOVERED:
        _record_extra_payment(db, case, event, event.payment_id, verified_by)
    return case.id


def handle_subscription_charged(db: Session, event: PaymentEvent, *, verified_by: str | None = None) -> str | None:
    """Pipeline C: the subscription was finally charged. This gives
    MANDATE_RECOVERED; RECOVERED means the customer paid a link."""
    case = find_open_mandate_case(db, event) if event.subscription_id else None
    if case is not None:
        _recover(db, case, event, CaseStatus.MANDATE_RECOVERED, verified_by)
        return case.id

    # Charged after all, for an invoice the customer had already paid our link for?
    case = find_mandate_case_for_invoice(db, event)
    if case is None or case.status not in _RECOVERED:
        logger.info("%s subscription %s has no open case", event.provider, event.subscription_id)
        return None
    payment_id = get_provider(event.provider).charged_payment_id(event.payment_id)
    if payment_id:  # None: this is only the invoice we marked as paid ourselves
        _record_extra_payment(db, case, event, payment_id, verified_by)
    return case.id


def _recover(
    db: Session,
    case: RecoveryCase,
    event: PaymentEvent,
    status: CaseStatus,
    verified_by: str | None,
    *,
    settle: bool = False,
) -> None:
    payment_id = get_provider(event.provider).charged_payment_id(event.payment_id) or event.payment_id
    amount = case.amount if event.amount is None else event.amount
    currency = event.currency or case.currency
    verified_by = _verified_by(event, verified_by)
    if payment_id:
        case.payment_id = payment_id
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.PAYMENT_CAPTURED,
        metadata={"payment_id": payment_id, "subscription_id": event.subscription_id},
    )
    # A payment can arrive before the case reached the stage where we expect it.
    transition_case(db, case, status, force=not can_transition(CaseStatus(case.status), status))

    record_ledger_entry(
        db,
        case_id=case.id,
        provider=case.provider,
        payment_id=payment_id,
        pipeline=case.pipeline,
        original_amount=case.amount,
        recovered_amount=amount,
        currency=currency,
        verified_by=verified_by,
        action=case.recommended_action,
        demo_data=case.demo_data,
    )
    if amount > 0:
        books.record_payment(
            db,
            case,
            payment_id=payment_id or event.event_id,
            amount=amount,
            currency=currency,
            verified_by=verified_by,
        )
    if settle and case.pipeline == PipelineType.MANDATE_FAILURE.value and case.subscription_id:
        queue_action(
            db,
            case,
            ActionType.SETTLE_SUBSCRIPTION,
            key=f"settle-{case.id}",
            payload={"invoice_id": case.invoice_id, "amount": amount, "currency": currency},
        )


def _record_extra_payment(
    db: Session, case: RecoveryCase, event: PaymentEvent, payment_id: str | None, verified_by: str | None
) -> None:
    """The customer paid again for something already paid. It is not recovered
    money: it is owed back to them, and reconciliation reports it until then."""
    if not payment_id or not event.amount:
        return
    recorded = books.record_payment(
        db,
        case,
        payment_id=payment_id,
        amount=event.amount,
        currency=event.currency or case.currency,
        verified_by=_verified_by(event, verified_by),
        extra=True,
    )
    if recorded:
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.EXTRA_PAYMENT, metadata={"payment_id": payment_id}
        )


# --- refunds -----------------------------------------------------------------


def _booked_payment(db: Session, event: PaymentEvent):
    """The ledger entry and case for a refund or dispute, or (None, None) when
    the payment was not recovered by us."""
    payment = books.find_payment(db, event.provider, event.payment_id)
    if payment:
        return payment, db.get(RecoveryCase, payment.case_id)
    return None, find_case_for_payment(db, event)


def handle_refund(db: Session, event: PaymentEvent, *, failed: bool) -> str | None:
    payment, case = _booked_payment(db, event)
    if payment is None:
        if case is not None and _is_open(case):
            raise NotReadyError(f"Refund {event.reference_id} came before its payment {event.payment_id}")
        return case.id if case else None

    verified_by = _verified_by(event, None)
    if failed:
        amount = books.reverse_refund(db, case, payment, refund_id=event.reference_id, verified_by=verified_by)
    else:
        amount = books.record_refund(
            db,
            case,
            payment,
            refund_id=event.reference_id,
            amount=event.amount,
            currency=event.currency,
            verified_by=verified_by,
        )
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.REFUND_FAILED if failed else AuditEventType.PAYMENT_REFUNDED,
        metadata={
            "refund_id": event.reference_id,
            "payment_id": event.payment_id,
            "amount": event.amount,
            "booked_amount": amount,
            "currency": event.currency,
        },
    )
    return case.id


# --- disputes ----------------------------------------------------------------


def handle_dispute(db: Session, event: PaymentEvent) -> str | None:
    payment, case = _booked_payment(db, event)
    email = event.customer_email or (case.customer_email if case else None)
    dispute = db.scalar(
        select(Dispute).where(Dispute.provider == event.provider, Dispute.dispute_id == event.reference_id)
    )
    if case is None and dispute is None and not _customer_cases(db, email):
        return None

    new_state = event.dispute_state.value
    old_state = dispute.state if dispute else None
    if old_state == new_state or (old_state in _ENDED_DISPUTES and new_state not in _ENDED_DISPUTES):
        return case.id if case else None  # repeated, or an older event that came late

    if dispute is None:
        dispute = Dispute(
            provider=event.provider,
            dispute_id=event.reference_id,
            payment_id=event.payment_id,
            case_id=case.id if case else None,
            customer_email=email,
            amount=event.amount,
            currency=event.currency,
        )
        db.add(dispute)
    dispute.state = new_state
    dispute.amount = event.amount or dispute.amount
    db.flush()

    if payment:
        books.move_dispute(db, case, payment, dispute, old_state=old_state, verified_by=_verified_by(event, None))
    record_audit(
        db,
        case_id=case.id if case else None,
        event_type=AuditEventType.DISPUTE_UPDATED,
        before_state=old_state,
        after_state=new_state,
        metadata={"dispute_id": event.reference_id, "amount": event.amount, "currency": event.currency},
    )

    affected = {c.id: c for c in _customer_cases(db, email)}
    if case:
        affected[case.id] = case
    for affected_case in affected.values():
        _apply_disputes(db, affected_case)
    return case.id if case else next(iter(affected), None)


def _customer_cases(db: Session, email: str | None) -> list[RecoveryCase]:
    """The customer's open cases. Someone who disputes one payment must not get
    messages about another."""
    if not email:
        return []
    return list(
        db.scalars(
            select(RecoveryCase).where(
                RecoveryCase.customer_email_key == email_key(email),
                RecoveryCase.status.in_([s.value for s in OPEN_STATUSES]),
            )
        )
    )


def has_pausing_dispute(db: Session, case_id: str | None, email: str | None) -> bool:
    who = Dispute.case_id == case_id
    if email:
        who = who | (Dispute.customer_email_key == email_key(email))
    return bool(
        db.scalar(select(func.count()).select_from(Dispute).where(who, Dispute.state.in_(_PAUSING_DISPUTES)))
    )


def _apply_disputes(db: Session, case: RecoveryCase) -> None:
    disputed = has_pausing_dispute(db, case.id, case.customer_email if _is_open(case) else None)
    if disputed == case.dispute_flag:
        return
    case.dispute_flag = disputed
    if not _is_open(case):
        return
    if not disputed:
        # An operator decides whether to go on; the console offers the action again.
        record_audit(db, case_id=case.id, event_type=AuditEventType.RECOVERY_UNPAUSED)
        return
    record_audit(db, case_id=case.id, event_type=AuditEventType.RECOVERY_PAUSED, metadata={"reason": "dispute"})
    withdraw_link(db, case)
    if (
        case.recommended_action == ActionType.CREATE_PAYMENT_LINK.value
        and case.status in {CaseStatus.ACTION_EXECUTED.value, CaseStatus.PAYMENT_PENDING.value}
    ):  # fmt: skip
        transition_case(db, case, CaseStatus.ACTION_PROPOSED, metadata={"reason": "dispute"})


# --- subscriptions the provider has given up on --------------------------------


def handle_subscription_stopped(db: Session, event: PaymentEvent) -> str | None:
    case = find_open_mandate_case(db, event) if event.subscription_id else None
    if case is None:
        return None
    status = event.subscription_status
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.PROVIDER_STOPPED_RETRYING,
        metadata={"subscription_status": status.value if status else None},
    )
    if status in {SubscriptionStatus.CANCELLED, SubscriptionStatus.EXPIRED}:
        transition_case(db, case, CaseStatus.STOPPED, metadata={"reason": f"subscription_{status.value}"})
        return case.id

    if case.active_payment_link_id or case.status not in {
        CaseStatus.PAYMENT_PENDING.value,
        CaseStatus.ACTION_PROPOSED.value,
    }:
        return case.id  # a link is out already, or a person has the case

    # Waiting for a retry no longer makes sense: the customer has to pay a link.
    from app.pipelines import base as pipeline_base  # deferred: avoid import cycle

    if case.status == CaseStatus.PAYMENT_PENDING.value:
        transition_case(db, case, CaseStatus.ACTION_PROPOSED, metadata={"reason": "provider_stopped_retrying"})
    case.recommended_action = ActionType.CREATE_PAYMENT_LINK.value
    case.clock_from = utcnow()
    db.flush()
    pipeline_base.execute_case(db, case)
    return case.id
