"""Fraud risk check: is it safe to help this payment go through?

A failed payment can be a stolen card, or someone testing a list of cards. A
recovery link would then help the attacker. Fixed rules look at recent payment
attempts by the same customer (email or phone) or with the same card, and give
a level: LOW goes on, MEDIUM needs a person, HIGH is blocked.

Payment providers do not send an IP address or device in their webhooks, so no
rule can use them. PayPal does not identify the card either.
"""
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import median

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.crypto import email_key, lookup_key
from app.db.models import PaymentAttempt, RecoveryCase, utcnow
from app.db.repositories import record_audit, transition_case, withdraw_link
from app.domain.enums import AuditEventType, CaseStatus, RiskLevel, RootCauseA
from app.domain.money import to_inr_paise
from app.providers.base import EventKind, PaymentEvent
from app.services import root_cause

RULES_VERSION = "fraud-rules-v1"

HOUR, DAY = timedelta(hours=1), timedelta(hours=24)
# rule -> (window, count that needs a person, count that is blocked)
MANY_FAILURES = (HOUR, 5, 10)  # failed payments by one customer or card
MANY_CARDS = (DAY, 3, 5)  # different cards tried by one customer
MANY_CUSTOMERS = (DAY, 3, 5)  # different customers trying one card
# Many strangers failing with the same amount, which is how a list of cards is
# tested. Never more than MEDIUM: a popular product can look like this too.
BURST_WINDOW, BURST_FAILURES, BURST_SHARE = timedelta(minutes=10), 10, 0.8
UNUSUAL_AMOUNT_TIMES, UNUSUAL_AMOUNT_HISTORY = 5, 3

# The provider or bank says the card is stolen, lost or used by a fraudster.
_REPORTED = {"fraudulent", "stolen_card", "lost_card", "merchant_blacklist", "9500", "9520"}
# It says so only as a possibility.
_SUSPECTED = {"pickup_card", "restricted_card", "security_violation", "5180", "payment_risk_check_failed"}

# Razorpay has been seen to fill this in when the customer gave no email. It is
# not one customer.
_NOT_AN_EMAIL = {"void@razorpay.com"}
_MOST_ROWS = 400

_HOLDABLE = {
    CaseStatus.ACTION_PROPOSED.value,
    CaseStatus.APPROVAL_REQUIRED.value,
    CaseStatus.ACTION_EXECUTED.value,
    CaseStatus.PAYMENT_PENDING.value,
}
# A case a person already has still shows them the risk.
_RECHECKED = _HOLDABLE | {CaseStatus.ESCALATED.value}


@dataclass(frozen=True)
class Signal:
    code: str
    level: RiskLevel
    detail: str  # for the operator; contains no personal data


@dataclass
class FraudAssessment:
    signals: list[Signal] = field(default_factory=list)

    @property
    def level(self) -> RiskLevel:
        if any(s.level == RiskLevel.HIGH for s in self.signals) or len(self.signals) >= 2:
            return RiskLevel.HIGH  # two separate warnings are one too many
        return RiskLevel.MEDIUM if self.signals else RiskLevel.LOW

    def to_json(self) -> list[dict]:
        return [{"code": s.code, "level": s.level.value, "detail": s.detail} for s in self.signals]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)  # SQLite


def _email_key(email: str | None) -> str | None:
    return None if (email or "").strip().lower() in _NOT_AN_EMAIL else email_key(email)


def _phone_key(phone: str | None) -> str | None:
    digits = "".join(c for c in phone or "" if c.isdigit())
    return lookup_key("phone", digits) if len(digits) >= 8 else None


def _instrument_key(provider: str, instrument: str | None) -> str | None:
    """Enough to see that two attempts used one card."""
    if not instrument:
        return None
    # The inner hash is what was stored before 0006, so old rows could be converted.
    return lookup_key("instrument", hashlib.sha256(f"{provider}:{instrument}".encode()).hexdigest()[:32])


# --- history -------------------------------------------------------------------


def record_attempt(db: Session, event: PaymentEvent, case: RecoveryCase | None) -> None:
    """Remember one payment attempt. Runs in the transaction of the event, so a
    repeated event cannot count twice."""
    captured = event.kind == EventKind.PAYMENT_CAPTURED
    if not event.payment_id or not event.amount or not event.currency:
        return
    if captured or event.event_type == "abandonment_scan":
        # Both can be told more than once about one payment.
        known = select(PaymentAttempt.id).where(
            PaymentAttempt.provider == event.provider, PaymentAttempt.payment_id == event.payment_id
        )
        if captured:
            known = known.where(PaymentAttempt.captured.is_(True))
        if db.scalar(known.limit(1)):
            return
    now = utcnow()
    occurred = datetime.fromtimestamp(event.occurred_at, timezone.utc) if event.occurred_at else now
    failure = event.failure
    category = root_cause.classify(failure_code=failure.code, failure_reason=failure.reason, failure_step=failure.step)
    db.add(
        PaymentAttempt(
            provider=event.provider,
            payment_id=event.payment_id,
            case_id=case.id if case else None,
            email_key=_email_key(event.customer_email or (case.customer_email if case else None)),
            phone_key=_phone_key(event.customer_phone or (case.customer_phone if case else None)),
            instrument_key=_instrument_key(event.provider, event.instrument),
            amount=event.amount,
            currency=event.currency,
            captured=captured,
            failure_code=failure.code,
            failure_reason=failure.reason,
            # Nobody is to blame for an outage, however often they try again.
            outage=not captured and category.category == RootCauseA.TRANSIENT_GATEWAY,
            occurred_at=min(occurred, now),
        )
    )
    db.flush()


def _most_within(attempts: list[PaymentAttempt], window: timedelta, key: Callable) -> int:
    """The most different keys in any one window. A row without a key is skipped."""
    rows = [(a.occurred_at, key(a)) for a in attempts if key(a)]
    best = 0
    for i, (start, _) in enumerate(rows):
        best = max(best, len({value for at, value in rows[i:] if at - start < window}))
    return best


# --- the rules -----------------------------------------------------------------


def _count_signal(code: str, rule: tuple, count: int, text: str) -> Signal | None:
    window, review, block = rule
    if count < review:
        return None
    hours = int(window.total_seconds() // 3600)
    period = "1 hour" if hours == 1 else f"{hours} hours"
    level = RiskLevel.HIGH if count >= block else RiskLevel.MEDIUM
    return Signal(code, level, f"{count} {text} within {period}")


def assess(db: Session, case: RecoveryCase) -> FraudAssessment:
    own = list(db.scalars(select(PaymentAttempt).where(PaymentAttempt.case_id == case.id)))
    emails = {_email_key(case.customer_email), *(a.email_key for a in own)} - {None}
    phones = {_phone_key(case.customer_phone), *(a.phone_key for a in own)} - {None}
    cards = {a.instrument_key for a in own} - {None}
    # Count from the attempt itself, so that a late or slow event, and a check
    # on the next morning, see the same evidence.
    latest = max((a.occurred_at for a in own), default=case.created_at or utcnow())

    def recent(*conditions) -> list[PaymentAttempt]:
        rows = db.scalars(
            select(PaymentAttempt)
            .where(or_(*conditions), PaymentAttempt.occurred_at > _aware(latest) - DAY)
            .order_by(PaymentAttempt.occurred_at.desc())
            .limit(_MOST_ROWS)
        )
        return list(rows)[::-1]

    is_customer = [PaymentAttempt.email_key.in_(emails), PaymentAttempt.phone_key.in_(phones)]
    by_customer = recent(*is_customer) if emails or phones else []
    by_card = recent(PaymentAttempt.instrument_key.in_(cards)) if cards else []

    def failures(attempts: list[PaymentAttempt]) -> int:
        return _most_within(attempts, MANY_FAILURES[0], lambda a: None if a.captured or a.outage else a.id)

    signals = [
        _reported_card(case, [a for a in own if not a.captured]),
        _count_signal(
            "MANY_FAILURES", MANY_FAILURES, max(failures(by_customer), failures(by_card)), "failed payments"
        ),
        _count_signal(
            "MANY_CARDS",
            MANY_CARDS,
            _most_within(by_customer, MANY_CARDS[0], lambda a: a.instrument_key),
            "different cards or UPI IDs used by one customer",
        ),
        _count_signal(
            "MANY_CUSTOMERS",
            MANY_CUSTOMERS,
            max(
                (
                    _most_within(
                        [a for a in by_card if a.instrument_key == card],
                        MANY_CUSTOMERS[0],
                        lambda a: a.email_key or a.phone_key,
                    )
                    for card in cards
                ),
                default=0,
            ),
            "different customers used the same card",
        ),
        _same_amount_burst(db, case, _aware(latest)) if own else None,
        _unusual_amount(db, case, is_customer) if emails or phones else None,
    ]
    return FraudAssessment([s for s in signals if s])


def _reported_card(case: RecoveryCase, own: list[PaymentAttempt]) -> Signal | None:
    words = {case.failure_code, case.failure_reason}
    for attempt in own:
        words |= {attempt.failure_code, attempt.failure_reason}
    if words & _REPORTED:
        return Signal("REPORTED_CARD", RiskLevel.HIGH, "The bank or provider reports the card as stolen, lost or fraudulent")
    if words & _SUSPECTED:
        return Signal("SUSPECTED_CARD", RiskLevel.MEDIUM, "The bank or provider refused the payment as risky")
    return None


def _same_amount_burst(db: Session, case: RecoveryCase, latest: datetime) -> Signal | None:
    same = select(func.count(), func.count(func.distinct(PaymentAttempt.email_key))).where(
        PaymentAttempt.provider == case.provider,
        PaymentAttempt.amount == case.amount,
        PaymentAttempt.currency == case.currency,
        PaymentAttempt.occurred_at > latest - BURST_WINDOW,
        PaymentAttempt.occurred_at <= latest,
        PaymentAttempt.outage.is_(False),
    )
    failed, customers = db.execute(same.where(PaymentAttempt.captured.is_(False))).one()
    if failed < BURST_FAILURES or customers < BURST_FAILURES // 2:
        return None  # few customers are the business of the other rules
    total = db.execute(same).one()[0]
    if failed / total < BURST_SHARE:
        return None
    return Signal(
        "SAME_AMOUNT_BURST",
        RiskLevel.MEDIUM,
        f"{failed} of {total} payments of this exact amount failed within 10 minutes, by different customers",
    )


def _unusual_amount(db: Session, case: RecoveryCase, is_customer: list) -> Signal | None:
    amount = to_inr_paise(case.amount, case.currency)
    if amount is None:
        return None
    paid = db.scalars(
        select(PaymentAttempt)
        .where(or_(*is_customer), PaymentAttempt.captured.is_(True))
        .order_by(PaymentAttempt.occurred_at.desc())
        .limit(20)
    )
    usual = [value for a in paid if (value := to_inr_paise(a.amount, a.currency))]
    if len(usual) < UNUSUAL_AMOUNT_HISTORY or amount <= UNUSUAL_AMOUNT_TIMES * median(usual):
        return None
    return Signal(
        "UNUSUAL_AMOUNT", RiskLevel.MEDIUM, f"{amount / median(usual):.0f} times what this customer usually pays"
    )


# --- what follows from it --------------------------------------------------------


def check_case(db: Session, case: RecoveryCase) -> FraudAssessment:
    """Assess the case and keep the result on it."""
    result = assess(db, case)
    if case.fraud_level != result.level.value or case.fraud_reasons != result.to_json():
        raised = result.level != RiskLevel.LOW and case.fraud_level != result.level.value
        case.fraud_level = result.level.value
        case.fraud_reasons = result.to_json()
        if raised:
            record_audit(
                db,
                case_id=case.id,
                event_type=AuditEventType.FRAUD_RISK_FOUND,
                metadata={"level": result.level.value, "signals": result.to_json(), "rules": RULES_VERSION},
            )
    return result


def recheck_related_cases(db: Session, case: RecoveryCase) -> None:
    """One more attempt can show that earlier ones were an attack too. Take back
    the links those cases already got."""
    own = list(db.scalars(select(PaymentAttempt).where(PaymentAttempt.case_id == case.id)))
    shared = [
        column.in_(values)
        for column, values in (
            (PaymentAttempt.email_key, {a.email_key for a in own} - {None}),
            (PaymentAttempt.phone_key, {a.phone_key for a in own} - {None}),
            (PaymentAttempt.instrument_key, {a.instrument_key for a in own} - {None}),
        )
        if values
    ]
    if not shared:
        return
    related = select(PaymentAttempt.case_id).where(or_(*shared), PaymentAttempt.case_id.is_not(None))
    # Always in the same order, so two workers do not wait for each other.
    cases = select(RecoveryCase).where(
        RecoveryCase.id.in_(related),
        RecoveryCase.status.in_(_RECHECKED),
        func.coalesce(RecoveryCase.fraud_level, "") != RiskLevel.HIGH.value,  # it cannot get worse
    )
    for other in list(db.scalars(cases.order_by(RecoveryCase.id))):
        if check_case(db, other).level == RiskLevel.HIGH and other.status in _HOLDABLE:
            withdraw_link(db, other)
            transition_case(db, other, CaseStatus.ESCALATED, metadata={"reason": "fraud_risk"})
    db.flush()
