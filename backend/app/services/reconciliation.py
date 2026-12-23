"""Compares our books with what the payment providers say.

It only reports. A difference means that something was missed or is wrong, and
a person has to look before any money is written up or down.
"""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import (
    ActionRecord,
    EventStore,
    LedgerTransaction,
    RecoveryCase,
    ReconciliationRun,
    utcnow,
)
from app.domain.enums import OPEN_STATUSES, CaseStatus, WorkStatus
from app.providers.base import DisputeState, ProviderError
from app.providers.registry import UnknownProviderError, get_provider, get_simulator
from app.services import books, recheck
from app.services.enrichment import is_captured

logger = logging.getLogger(__name__)

_MONEY_TAKEN = {DisputeState.OPEN, DisputeState.LOST}


class _Report:
    def __init__(self) -> None:
        self.checked = 0
        self.not_checked = 0
        self.issues: list[dict] = []

    def add(self, kind: str, detail: str, **fields) -> None:
        """Amounts are in the smallest unit of `currency`."""
        self.issues.append({"kind": kind, "detail": detail, **fields})


def run(db: Session) -> ReconciliationRun:
    record = ReconciliationRun(started_at=utcnow(), issues=[])
    since = record.started_at - timedelta(days=get_settings().reconciliation_window_days)
    report = _Report()
    _check_books(db, report)
    _check_payments(db, report, since)
    _check_cases(db, report, since)
    _check_queues(db, report)

    record.checked, record.not_checked, record.issues = report.checked, report.not_checked, report.issues
    record.finished_at = utcnow()
    db.add(record)
    db.commit()
    return record


def _is_forgotten(provider: str, created_at: datetime) -> bool:
    """A simulated provider starts empty with every restart, so it cannot be
    asked about anything older."""
    if not get_settings().demo_mode:
        return False
    created_at = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
    return created_at.timestamp() < get_simulator(provider).started_at


def _check_books(db: Session, report: _Report) -> None:
    for transaction in books.unbalanced_transactions(db):
        report.add(
            "unbalanced",
            f"The lines of {transaction.kind} {transaction.reference} do not add up to zero",
            provider=transaction.provider,
            case_id=transaction.case_id,
            payment_id=transaction.payment_id,
        )
    for case_id, totals in books.totals_by_case(db).items():
        if totals.owed:
            report.add(
                "extra_payment",
                "The customer paid twice and has to get this amount back",
                case_id=case_id,
                ours=totals.owed,
                theirs=0,
                currency=totals.currency,
            )
    missing = select(RecoveryCase).where(
        RecoveryCase.status.in_([CaseStatus.RECOVERED.value, CaseStatus.MANDATE_RECOVERED.value]),
        RecoveryCase.id.not_in(select(LedgerTransaction.case_id)),
    )
    for case in db.scalars(missing):
        report.add(
            "not_in_ledger",
            "The case is marked as recovered, but the ledger has no payment for it",
            provider=case.provider,
            case_id=case.id,
            payment_id=case.payment_id,
        )


def _check_payments(db: Session, report: _Report, since: datetime) -> None:
    payments = db.scalars(
        select(LedgerTransaction).where(
            LedgerTransaction.kind.in_([books.PAYMENT, books.EXTRA_PAYMENT]), LedgerTransaction.created_at >= since
        )
    )
    for entry in list(payments):
        if _is_forgotten(entry.provider, entry.created_at):
            report.not_checked += 1
            continue
        try:
            _check_payment(db, report, entry)
        except (ProviderError, UnknownProviderError) as exc:
            logger.warning("Payment %s could not be checked: %s", entry.payment_id, exc)
            report.not_checked += 1


def _check_payment(db: Session, report: _Report, entry: LedgerTransaction) -> None:
    provider = get_provider(entry.provider)
    payment = provider.fetch_payment(entry.payment_id)
    where = {
        "provider": entry.provider,
        "case_id": entry.case_id,
        "payment_id": entry.payment_id,
        "currency": entry.currency,
    }
    booked = sum(line.amount for line in entry.lines if line.amount > 0)
    if not is_captured(payment):
        report.checked += 1
        report.add("payment_unknown", "The provider has no such completed payment", ours=booked, theirs=0, **where)
        return
    if (payment.amount, payment.currency) != (booked, entry.currency):
        report.checked += 1
        other = "currency" if payment.currency != entry.currency else "amount"
        report.add("amount_differs", f"The provider has another {other} for this payment", ours=booked, theirs=payment.amount, **where)
        return

    returned = booked - books.balance_of(db, entry.provider, entry.payment_id)
    if payment.refunded is None:  # PayPal says "partly refunded" without the amount
        if returned:
            report.not_checked += 1
        else:
            report.checked += 1
            report.add("refund_missing", "The provider refunded part of this payment", ours=0, theirs=None, **where)
        return
    disputed = sum(d.amount for d in provider.fetch_disputes(entry.payment_id) if d.state in _MONEY_TAKEN)
    report.checked += 1
    theirs = min(payment.refunded + disputed, payment.amount)
    if returned != theirs:
        report.add(
            "returned_differs",
            f"Refunded {payment.refunded} and disputed {disputed} at the provider (smallest unit)",
            ours=returned,
            theirs=theirs,
            **where,
        )


def _check_cases(db: Session, report: _Report, since: datetime) -> None:
    """Money that arrived for a case that does not know about it."""
    unpaid = [*OPEN_STATUSES, CaseStatus.EXPIRED, CaseStatus.STOPPED, CaseStatus.ABANDONED_UNRECOVERED]
    cases = db.scalars(
        select(RecoveryCase).where(
            RecoveryCase.status.in_([s.value for s in unpaid]), RecoveryCase.created_at >= since
        )
    )
    for case in list(cases):
        if _is_forgotten(case.provider, case.created_at):
            report.not_checked += 1
            continue
        try:
            event = recheck.find_payment_event(db, case)
        except (ProviderError, UnknownProviderError) as exc:
            logger.warning("Case %s could not be checked: %s", case.id, exc)
            report.not_checked += 1
            continue
        report.checked += 1
        if event:
            report.add(
                "payment_not_recorded",
                "The provider has a payment for this case that we never recorded",
                provider=case.provider,
                case_id=case.id,
                payment_id=event.payment_id,
                ours=0,
                theirs=event.amount,
                currency=event.currency,
            )


def _check_queues(db: Session, report: _Report) -> None:
    for model, kind, what in ((EventStore, "failed_event", "webhook"), (ActionRecord, "failed_action", "action")):
        failed = db.scalar(select(func.count()).select_from(model).where(model.status == WorkStatus.FAILED.value))
        if failed:
            report.add(kind, f"{failed} {what if failed == 1 else what + 's'} failed too often and need a person")
