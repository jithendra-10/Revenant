"""The double-entry ledger. This is the only module that writes to it.

Each movement of money is one transaction whose lines add up to zero:

    payment         provider balance  +   recovered payments  -
    extra payment   provider balance  +   owed to customers   -
    refund          refunds           +   provider balance    -
    dispute opened  held in dispute   +   provider balance    -
    dispute won     provider balance  +   held in dispute     -
    dispute lost    chargeback losses +   held in dispute     -

So the net recovered amount of a payment is simply what is left of it in the
provider balance. Amounts are whole numbers in the smallest currency unit, and
currencies are never added together.
"""
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Dispute, LedgerLine, LedgerTransaction, RecoveryCase, utcnow
from app.domain.enums import Account
from app.providers.base import DisputeState

PAYMENT, EXTRA_PAYMENT = "payment", "extra_payment"
_PAYMENT_KINDS = (PAYMENT, EXTRA_PAYMENT)


class UnbalancedTransactionError(Exception):
    pass


def _post(
    db: Session,
    case: RecoveryCase,
    *,
    kind: str,
    reference: str,
    payment_id: str,
    currency: str,
    debit: Account,
    credit: Account,
    amount: int,
    verified_by: str,
) -> LedgerTransaction:
    if amount <= 0:
        raise UnbalancedTransactionError(f"{kind} {reference} has the amount {amount}")
    transaction = LedgerTransaction(
        kind=kind,
        provider=case.provider,
        reference=reference,
        case_id=case.id,
        payment_id=payment_id,
        currency=currency,
        verified_by=verified_by,
        demo_data=case.demo_data,
        lines=[
            LedgerLine(account=debit.value, amount=amount),
            LedgerLine(account=credit.value, amount=-amount),
        ],
    )
    db.add(transaction)
    # The balance was read before this. Changing the case makes a second worker
    # that read the same balance fail and start again (see RecoveryCase.version).
    case.updated_at = utcnow()
    db.flush()
    return transaction


def _find(db: Session, provider: str, kind: str, reference: str) -> LedgerTransaction | None:
    return db.scalar(
        select(LedgerTransaction).where(
            LedgerTransaction.provider == provider,
            LedgerTransaction.kind == kind,
            LedgerTransaction.reference == reference,
        )
    )


def find_payment(db: Session, provider: str, payment_id: str | None) -> LedgerTransaction | None:
    if not payment_id:
        return None
    return db.scalar(
        select(LedgerTransaction).where(
            LedgerTransaction.provider == provider,
            LedgerTransaction.payment_id == payment_id,
            LedgerTransaction.kind.in_(_PAYMENT_KINDS),
        )
    )


def balance_of(db: Session, provider: str, payment_id: str) -> int:
    """What is left of this payment at the provider."""
    return (
        db.scalar(
            select(func.sum(LedgerLine.amount))
            .join(LedgerTransaction, LedgerTransaction.id == LedgerLine.transaction_id)
            .where(
                LedgerTransaction.provider == provider,
                LedgerTransaction.payment_id == payment_id,
                LedgerLine.account == Account.PROVIDER_BALANCE.value,
            )
        )
        or 0
    )


def record_payment(
    db: Session,
    case: RecoveryCase,
    *,
    payment_id: str,
    amount: int,
    currency: str,
    verified_by: str,
    extra: bool = False,
) -> LedgerTransaction | None:
    """None if this payment is already in the ledger."""
    if find_payment(db, case.provider, payment_id):
        return None
    return _post(
        db,
        case,
        kind=EXTRA_PAYMENT if extra else PAYMENT,
        reference=payment_id,
        payment_id=payment_id,
        currency=currency,
        debit=Account.PROVIDER_BALANCE,
        credit=Account.OWED_TO_CUSTOMERS if extra else Account.RECOVERED_PAYMENTS,
        amount=amount,
        verified_by=verified_by,
    )


def _returned_account(payment: LedgerTransaction, normal: Account) -> Account:
    """Money given back from an extra payment settles what we owed."""
    return Account.OWED_TO_CUSTOMERS if payment.kind == EXTRA_PAYMENT else normal


def _check_currency(payment: LedgerTransaction, currency: str) -> None:
    if payment.currency != currency:
        raise ValueError(f"Payment {payment.payment_id} is in {payment.currency}, not {currency}")


def record_refund(
    db: Session,
    case: RecoveryCase,
    payment: LedgerTransaction,
    *,
    refund_id: str,
    amount: int,
    currency: str,
    verified_by: str,
) -> int:
    """Returns the amount written. That is less than `amount`, or 0, when a
    dispute already took the same money back: it can only leave once."""
    _check_currency(payment, currency)
    if _find(db, payment.provider, "refund", refund_id):
        return 0
    amount = min(amount, balance_of(db, payment.provider, payment.payment_id))
    if amount <= 0:
        return 0
    _post(
        db,
        case,
        kind="refund",
        reference=refund_id,
        payment_id=payment.payment_id,
        currency=currency,
        debit=_returned_account(payment, Account.REFUNDS),
        credit=Account.PROVIDER_BALANCE,
        amount=amount,
        verified_by=verified_by,
    )
    return amount


def reverse_refund(
    db: Session, case: RecoveryCase, payment: LedgerTransaction, *, refund_id: str, verified_by: str
) -> int:
    """The refund failed, so the money is still ours."""
    refund = _find(db, payment.provider, "refund", refund_id)
    if not refund or _find(db, payment.provider, "refund_failed", refund_id):
        return 0
    amount = sum(line.amount for line in refund.lines if line.amount > 0)
    _post(
        db,
        case,
        kind="refund_failed",
        reference=refund_id,
        payment_id=payment.payment_id,
        currency=refund.currency,
        debit=Account.PROVIDER_BALANCE,
        credit=_returned_account(payment, Account.REFUNDS),
        amount=amount,
        verified_by=verified_by,
    )
    return amount


def _dispute_account(payment: LedgerTransaction, state: str | None) -> Account:
    if state == DisputeState.OPEN.value:
        return _returned_account(payment, Account.HELD_IN_DISPUTE)
    if state == DisputeState.LOST.value:
        return _returned_account(payment, Account.CHARGEBACK_LOSSES)
    return Account.PROVIDER_BALANCE


def move_dispute(
    db: Session,
    case: RecoveryCase,
    payment: LedgerTransaction,
    dispute: Dispute,
    *,
    old_state: str | None,
    verified_by: str,
) -> None:
    """Move the disputed money to the account for the dispute's new state."""
    _check_currency(payment, dispute.currency)
    source, target = _dispute_account(payment, old_state), _dispute_account(payment, dispute.state)
    if source == target:
        return
    if source == Account.PROVIDER_BALANCE:
        amount = min(dispute.amount, balance_of(db, payment.provider, payment.payment_id))
    else:
        amount = dispute.booked_amount
    if amount > 0:
        moves = db.scalar(
            select(func.count())
            .select_from(LedgerTransaction)
            .where(
                LedgerTransaction.provider == payment.provider,
                LedgerTransaction.reference.startswith(f"{dispute.dispute_id}#", autoescape=True),
            )
        )
        _post(
            db,
            case,
            kind=f"dispute_{dispute.state.lower()}",
            reference=f"{dispute.dispute_id}#{moves + 1}",
            payment_id=payment.payment_id,
            currency=dispute.currency,
            debit=target,
            credit=source,
            amount=amount,
            verified_by=verified_by,
        )
    dispute.booked_amount = 0 if target == Account.PROVIDER_BALANCE else amount


# --- reading -----------------------------------------------------------------


@dataclass
class Totals:
    currency: str
    recovered: int = 0  # before anything was given back
    refunded: int = 0
    held: int = 0
    lost: int = 0
    owed: int = 0  # paid twice and not refunded yet

    @property
    def net(self) -> int:
        return self.recovered - self.refunded - self.held - self.lost


def totals_by_case(db: Session, case_ids: list[str] | None = None) -> dict[str, Totals]:
    stmt = (
        select(
            LedgerTransaction.case_id,
            LedgerTransaction.currency,
            LedgerLine.account,
            func.sum(LedgerLine.amount),
        )
        .join(LedgerLine, LedgerLine.transaction_id == LedgerTransaction.id)
        .group_by(LedgerTransaction.case_id, LedgerTransaction.currency, LedgerLine.account)
    )
    if case_ids is not None:
        stmt = stmt.where(LedgerTransaction.case_id.in_(case_ids))
    totals: dict[str, Totals] = {}
    for case_id, currency, account, amount in db.execute(stmt):
        row = totals.setdefault(case_id, Totals(currency))
        match Account(account):
            case Account.RECOVERED_PAYMENTS:
                row.recovered = -amount
            case Account.REFUNDS:
                row.refunded = amount
            case Account.HELD_IN_DISPUTE:
                row.held = amount
            case Account.CHARGEBACK_LOSSES:
                row.lost = amount
            case Account.OWED_TO_CUSTOMERS:
                row.owed = -amount
    return totals


def account_balances(db: Session) -> list[tuple[str, str, int]]:
    """(currency, account, balance). Each currency adds up to zero."""
    rows = db.execute(
        select(LedgerTransaction.currency, LedgerLine.account, func.sum(LedgerLine.amount))
        .join(LedgerLine, LedgerLine.transaction_id == LedgerTransaction.id)
        .group_by(LedgerTransaction.currency, LedgerLine.account)
        .order_by(LedgerTransaction.currency, LedgerLine.account)
    )
    return [(currency, account, int(amount)) for currency, account, amount in rows]


def unbalanced_transactions(db: Session) -> list[LedgerTransaction]:
    """Must always be empty. Anything here was changed outside this module."""
    broken = (
        select(LedgerTransaction.id)
        .outerjoin(LedgerLine, LedgerLine.transaction_id == LedgerTransaction.id)
        .group_by(LedgerTransaction.id)
        .having(func.coalesce(func.sum(LedgerLine.amount), 1) != 0)
    )
    return list(db.scalars(select(LedgerTransaction).where(LedgerTransaction.id.in_(broken))))


def returned_by_payment(db: Session, provider: str, payment_id: str) -> int:
    """Everything that left the provider balance again for this payment."""
    payment = find_payment(db, provider, payment_id)
    paid = sum(line.amount for line in payment.lines if line.amount > 0) if payment else 0
    return paid - balance_of(db, provider, payment_id)
