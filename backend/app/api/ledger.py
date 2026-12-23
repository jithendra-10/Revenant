"""Recovery Ledger read API (spec section 25). Only verified outcomes appear here."""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.serializers import ledger_to_dict
from app.db.models import RecoveryLedger
from app.db.session import get_db

router = APIRouter(prefix="/ledger", tags=["ledger"])


@router.get("")
def list_ledger(db: Session = Depends(get_db)):
    stmt = select(RecoveryLedger).order_by(RecoveryLedger.verified_at.desc()).limit(200)
    entries = list(db.scalars(stmt))
    return {"data": [ledger_to_dict(e) for e in entries], "meta": {"count": len(entries)}}
