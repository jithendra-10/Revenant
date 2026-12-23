"""Carries out queued actions: the only code that changes anything outside our
database (outbox pattern).

1. The decision and the queued action are committed together.
2. A worker claims the action and commits the claim.
3. The provider is called with the action's own idempotency key.
4. The result is committed.

After a crash between any two steps the claim runs out and the action starts
again at step 2. The provider recognises the key, so nothing happens twice.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.config import get_settings
from app.db.models import ActionRecord, RecoveryCase, utcnow
from app.db.repositories import (
    queue_action,
    queue_link_cancellation,
    record_audit,
    transition_case,
)
from app.domain.enums import (
    ActionType,
    AuditEventType,
    BlockReason,
    CaseStatus,
    PipelineType,
    WorkStatus,
)
from app.providers.base import LinkState, PaymentProvider
from app.providers.registry import get_provider
from app.services import contacts, email, fraud, llm_receipt, recheck, safety_gate, voice, work_queue

logger = logging.getLogger(__name__)

# Our own idempotency key for an email is only remembered for 24 hours.
_EMAIL_KEY_LIFETIME = timedelta(hours=23)


@dataclass
class Done:
    status: str
    result: dict = field(default_factory=dict)
    external_ref: str | None = None
    # Runs in the transaction that saves the result, with the case as it is then.
    then: Callable[[RecoveryCase], None] | None = None


@dataclass
class Wait:
    until: datetime
    reason: str


@dataclass
class Cancel:
    reason: str


class PermanentError(Exception):
    """Trying again cannot help."""


# --- running -----------------------------------------------------------------


def run_case_actions(db: Session, case_id: str) -> None:
    """Do everything that is due for this case, including what that leads to."""
    for _ in range(20):
        ids = work_queue.due_ids(db, ActionRecord, ActionRecord.created_at, where=(ActionRecord.case_id == case_id,))
        if not ids:
            return
        for action_id in ids:
            run_action(db, action_id)


def run_link_cancellations(db: Session) -> None:
    """A dispute or a fraud sign can close links of other cases than the one the
    event was about. A link that must not be paid should not wait for the worker."""
    is_cancellation = ActionRecord.action_type == ActionType.CANCEL_PAYMENT_LINK.value
    for action_id in work_queue.due_ids(db, ActionRecord, ActionRecord.created_at, where=(is_cancellation,)):
        run_action(db, action_id)


def run_due_actions(db: Session, *, now: datetime | None = None) -> int:
    ids = work_queue.due_ids(db, ActionRecord, ActionRecord.created_at, now=now)
    return sum(run_action(db, action_id, now=now) for action_id in ids)


def run_action(db: Session, action_id: str, *, now: datetime | None = None) -> bool:
    """False if another worker has it, or it is not due."""
    if not work_queue.claim(db, ActionRecord, action_id, now=now):
        return False
    action = db.get(ActionRecord, action_id)
    case = db.get(RecoveryCase, action.case_id)
    handler = _HANDLERS[ActionType(action.action_type)]
    try:
        outcome = handler(db, action, case, now or utcnow())
        _save(db, action_id, outcome)
    except Exception as exc:  # noqa: BLE001 - one bad action must not stop the queue
        db.rollback()
        logger.exception("Action %s (%s) failed", action_id, handler.__name__)
        _save_failure(db, action_id, exc)
    return True


def _save(db: Session, action_id: str, outcome: Done | Wait | Cancel) -> None:
    for attempt in range(5):
        action = db.get(ActionRecord, action_id, populate_existing=True)
        case = db.get(RecoveryCase, action.case_id, populate_existing=True)
        try:
            if isinstance(outcome, Done):
                work_queue.finish(action, outcome.status)
                action.result = outcome.result
                action.external_ref = outcome.external_ref
                action.last_error = None
                if outcome.then:
                    outcome.then(case)
            elif isinstance(outcome, Wait):
                work_queue.wait_until(action, outcome.until, outcome.reason)
                record_audit(
                    db,
                    case_id=case.id,
                    event_type=AuditEventType.MESSAGE_DELAYED,
                    metadata={
                        "action": action.action_type,
                        "block_reason": outcome.reason,
                        "until": outcome.until.isoformat(),
                    },
                )
            else:
                work_queue.finish(action, WorkStatus.CANCELLED.value)
                action.last_error = outcome.reason
                record_audit(
                    db,
                    case_id=case.id,
                    event_type=AuditEventType.ACTION_CANCELLED,
                    metadata={"action": action.action_type, "reason": outcome.reason},
                )
            db.commit()
            return
        except StaleDataError:
            # A webhook changed the case meanwhile. The call is done, so only
            # save again, on top of the newer case.
            db.rollback()
            if attempt == 4:
                raise


def _save_failure(db: Session, action_id: str, exc: Exception) -> None:
    action = db.get(ActionRecord, action_id, populate_existing=True)
    case = db.get(RecoveryCase, action.case_id, populate_existing=True)
    message = str(exc) or type(exc).__name__
    if work_queue.fail_attempt(action, message, permanent=isinstance(exc, PermanentError)):
        is_email = action.action_type == ActionType.SEND_EMAIL_RECOVERY.value
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.EMAIL_FAILED if is_email else AuditEventType.ACTION_FAILED,
            metadata={"action": action.action_type, "reason": message[:500]},
        )
        if is_email:
            contacts.release_contact(db, action.id)
        elif case.status == CaseStatus.ACTION_EXECUTED.value and action.action_type == case.recommended_action:
            transition_case(db, case, CaseStatus.ESCALATED, metadata={"reason": "action_failed"})
    db.commit()


# --- the actions -------------------------------------------------------------


def _check(
    db: Session, case: RecoveryCase, action_type: ActionType, provider: PaymentProvider, now: datetime, history=None
) -> safety_gate.SafetyGateResult:
    return safety_gate.evaluate(
        case,
        action_type,
        provider=provider,
        settings=get_settings(),
        in_progress=True,
        contacts=history,
        fraud=fraud.assess(db, case),
        now=now,
    )


def _blocked(result: safety_gate.SafetyGateResult) -> Wait | Cancel:
    if result.retry_after:
        return Wait(result.retry_after, result.block_reason.value)
    return Cancel(result.block_reason.value)


def _create_link(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done | Wait | Cancel:
    provider = get_provider(case.provider)
    payload = action.payload
    allowed = _check(db, case, ActionType.CREATE_PAYMENT_LINK, provider, now)
    if not allowed.allowed:
        return _blocked(allowed)
    if payload["expires_at"] <= now.timestamp():
        raise PermanentError("The link could not be created before it would expire")

    link = provider.create_payment_link(
        amount=payload["amount"],
        currency=payload["currency"],
        description="Complete your payment",
        expires_at=payload["expires_at"],
        case_id=case.id,
        idempotency_key=action.idempotency_key,
    )

    def then(case: RecoveryCase) -> None:
        if case.status != CaseStatus.ACTION_EXECUTED.value or case.dispute_flag:
            queue_link_cancellation(db, case, link.id)  # paid, stopped or disputed while we were waiting
            return
        case.active_payment_link_id = link.id
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.ACTION_EXECUTED,
            actor=payload["actor"],
            metadata={"action": action.action_type, "link_id": link.id},
        )
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=payload["actor"])
        message = {"url": link.url, "expires_at": link.expires_at}
        if case.customer_email:  # Stripe and PayPal do not always say who the customer is
            queue_action(
                db, case, ActionType.SEND_EMAIL_RECOVERY, key=f"email-{action.idempotency_key}", payload=message
            )
        # The voice script is in Hinglish.
        if case.pipeline == PipelineType.PAYMENT_FAILURE.value and case.customer_phone and case.currency == "INR":
            queue_action(
                db, case, ActionType.GENERATE_VOICE_MESSAGE, key=f"voice-{action.idempotency_key}", payload=message
            )

    return Done("created", {"id": link.id, "url": link.url, "expires_at": link.expires_at}, link.id, then)


def _retry_mandate(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done | Wait | Cancel:
    provider = get_provider(case.provider)
    allowed = _check(db, case, ActionType.RETRY_MANDATE, provider, now)
    if not allowed.allowed:
        return _blocked(allowed)
    retry = provider.retry_subscription(
        case.subscription_id, max_amount=case.amount, idempotency_key=action.idempotency_key
    )

    def then(case: RecoveryCase) -> None:
        if case.status != CaseStatus.ACTION_EXECUTED.value:
            return  # already paid or stopped
        actor = action.payload["actor"]
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.ACTION_EXECUTED,
            actor=actor,
            metadata={"action": action.action_type},
        )
        transition_case(db, case, CaseStatus.PAYMENT_PENDING, actor=actor)
        if case.customer_email:
            queue_action(db, case, ActionType.SEND_EMAIL_RECOVERY, key=f"email-{action.idempotency_key}")

    return Done(retry.status, {"status": retry.status, "reason": retry.reason}, case.subscription_id, then)


def _link_expired(payload: dict, at: datetime) -> bool:
    return bool(payload.get("expires_at")) and payload["expires_at"] <= at.timestamp()


def _message_block(db, case, action, action_type, provider, now, history=None) -> Wait | Cancel | None:
    allowed = _check(db, case, action_type, provider, now, history)
    outcome = None if allowed.allowed else _blocked(allowed)
    sent_at = outcome.until if isinstance(outcome, Wait) else now
    if not isinstance(outcome, Cancel) and _link_expired(action.payload, sent_at):
        return Cancel("The link expires before this message may be sent")
    return outcome


def _send_email(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done | Wait | Cancel:
    provider = get_provider(case.provider)
    reservation = contacts.find_reservation(db, action.id)
    # With a reservation this is a repeated try: the limits already counted it.
    history = None if reservation else contacts.recent_contacts(db, case.customer_email, now)
    blocked = _message_block(db, case, action, ActionType.SEND_EMAIL_RECOVERY, provider, now, history)
    if blocked:
        if reservation and isinstance(blocked, Wait):
            contacts.release_contact(db, action.id)
        return blocked
    if reservation:
        reserved_at = reservation.created_at
        if reserved_at.tzinfo is None:  # SQLite
            reserved_at = reserved_at.replace(tzinfo=timezone.utc)
        if now - reserved_at > _EMAIL_KEY_LIFETIME:
            raise PermanentError("It is not known whether this email was sent, and it is too late to ask safely")
    elif not contacts.reserve_contact(db, case.customer_email, action.id, now):
        return Wait(now + timedelta(minutes=1), BlockReason.CONTACT_COOLDOWN.value)

    sent = email.send_recovery_email(
        case,
        url=action.payload.get("url"),
        expires_at=action.payload.get("expires_at"),
        settings=get_settings(),
        idempotency_key=action.idempotency_key,
    )

    def then(case: RecoveryCase) -> None:
        case.contact_count += 1
        action.payload = {**action.payload, "subject": sent["subject"]}
        simulated = sent["status"] == "simulated"
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.EMAIL_SIMULATED if simulated else AuditEventType.EMAIL_SENT,
            metadata=sent,
        )

    return Done(sent["status"], sent, sent.get("email_id"), then)


def _generate_voice(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done | Wait | Cancel:
    provider = get_provider(case.provider)
    blocked = _message_block(db, case, action, ActionType.GENERATE_VOICE_MESSAGE, provider, now)
    if blocked:
        return blocked
    result = voice.generate_voice_message(
        case, link_url=action.payload["url"], expires_at=action.payload.get("expires_at")
    )

    def then(case: RecoveryCase) -> None:
        action.payload = {**action.payload, "script": result["script"]}
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.VOICE_GENERATED, metadata={"status": result["status"]}
        )

    return Done(result["status"], result, then=then)


def _cancel_link(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done:
    link_id = action.payload["link_id"]
    state = get_provider(case.provider).cancel_payment_link(link_id)

    def then(case: RecoveryCase) -> None:
        record_audit(
            db, case_id=case.id, event_type=AuditEventType.LINK_CLOSED, metadata={"link_id": link_id, "state": state.value}
        )
        if state == LinkState.PAID:
            # Paid just before we could cancel. Do not wait for the webhook.
            recheck.recheck_case(db, case, link_id=link_id)

    return Done(state.value, {"id": link_id}, link_id, then)


def _settle_subscription(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done:
    payload = action.payload
    settled = get_provider(case.provider).settle_subscription(
        case.subscription_id,
        invoice_id=payload["invoice_id"],
        amount=payload["amount"],
        currency=payload["currency"],
        idempotency_key=action.idempotency_key,
    )
    result = {"status": settled.status, "reason": settled.reason}

    def then(case: RecoveryCase) -> None:
        record_audit(db, case_id=case.id, event_type=AuditEventType.SUBSCRIPTION_SETTLED, metadata=result)

    return Done(settled.status, result, case.subscription_id, then)


def _resume_case(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done | Cancel:
    from app.pipelines import base as pipeline_base  # deferred: avoid import cycle

    if case.status != CaseStatus.ACTION_PROPOSED.value:
        return Cancel(BlockReason.CASE_NOT_ACTIONABLE.value)
    return Done(WorkStatus.DONE.value, then=lambda case: pipeline_base.execute_case(db, case))


def _generate_receipt(db: Session, action: ActionRecord, case: RecoveryCase, now: datetime) -> Done:
    llm_receipt.generate_receipt(db, case, settings=get_settings(), **action.payload)
    return Done(WorkStatus.DONE.value)


_HANDLERS = {
    ActionType.CREATE_PAYMENT_LINK: _create_link,
    ActionType.RETRY_MANDATE: _retry_mandate,
    ActionType.SEND_EMAIL_RECOVERY: _send_email,
    ActionType.GENERATE_VOICE_MESSAGE: _generate_voice,
    ActionType.CANCEL_PAYMENT_LINK: _cancel_link,
    ActionType.SETTLE_SUBSCRIPTION: _settle_subscription,
    ActionType.RESUME_CASE: _resume_case,
    ActionType.GENERATE_RECEIPT: _generate_receipt,
}
