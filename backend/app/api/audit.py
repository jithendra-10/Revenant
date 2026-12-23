"""Audit trail read API (spec section 24). Append-only records, read-only surface."""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.serializers import audit_to_dict
from app.db.models import AuditLog
from app.db.session import get_db

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("")
def list_audit(case_id: str | None = None, db: Session = Depends(get_db)):
    stmt = select(AuditLog).order_by(AuditLog.timestamp.desc()).limit(500)
    if case_id:
        stmt = stmt.where(AuditLog.case_id == case_id)
    entries = list(db.scalars(stmt))
    return {"data": [audit_to_dict(e) for e in entries], "meta": {"count": len(entries)}}
