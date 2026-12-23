"""Ledger and reconciliation API (spec section 25). Only verified money appears here."""
from collections import defaultdict

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import may_operate
from app.api.serializers import ledger_to_dict, reconciliation_to_dict, transaction_to_dict
from app.db.models import LedgerTransaction, ReconciliationRun, RecoveryLedger
from app.db.session import get_db
from app.domain.money import to_major
from app.services import books, reconciliation

router = APIRouter(tags=["ledger"])


@router.get("/ledger")
def list_ledger(db: Session = Depends(get_db)):
    """One row per recovered case, with what was given back since."""
    stmt = select(RecoveryLedger).order_by(RecoveryLedger.verified_at.desc()).limit(200)
    entries = list(db.scalars(stmt))
    totals = books.totals_by_case(db, [e.case_id for e in entries])
    return {"data": [ledger_to_dict(e, totals.get(e.case_id)) for e in entries], "meta": {"count": len(entries)}}


@router.get("/ledger/balances")
def get_balances(db: Session = Depends(get_db)):
    """The trial balance: in each currency the accounts must add up to zero."""
    by_currency: dict[str, dict[str, int]] = defaultdict(dict)
    for currency, account, amount in books.account_balances(db):
        by_currency[currency][account] = amount
    return {
        "data": [
            {
                "currency": currency,
                "accounts": [{"account": a, "balance": to_major(v, currency)} for a, v in accounts.items()],
                "balanced": sum(accounts.values()) == 0,
            }
            for currency, accounts in by_currency.items()
        ],
        "meta": {"unbalanced_transactions": len(books.unbalanced_transactions(db))},
    }


@router.get("/ledger/transactions")
def list_transactions(case_id: str | None = None, db: Session = Depends(get_db)):
    stmt = select(LedgerTransaction).order_by(LedgerTransaction.created_at.desc()).limit(200)
    if case_id:
        stmt = stmt.where(LedgerTransaction.case_id == case_id)
    return {"data": [transaction_to_dict(t) for t in db.scalars(stmt)]}


@router.get("/reconciliation")
def latest_reconciliation(db: Session = Depends(get_db)):
    run = db.scalar(select(ReconciliationRun).order_by(ReconciliationRun.started_at.desc()).limit(1))
    return {"data": reconciliation_to_dict(run) if run else None}


@router.post("/reconciliation", dependencies=[Depends(may_operate)])
def run_reconciliation(db: Session = Depends(get_db)):
    """Compare the ledger with the providers now. It changes nothing else."""
    return {"data": reconciliation_to_dict(reconciliation.run(db))}
