"""Checks shared by the case and approval routes."""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.models import RecoveryCase
from app.db.repositories import get_case
from app.domain.enums import CaseStatus


def api_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"error": {"code": code, "message": message}})


def get_case_or_404(db: Session, case_id: str) -> RecoveryCase:
    case = get_case(db, case_id)
    if not case:
        raise api_error(404, "CASE_NOT_FOUND", f"No case {case_id}")
    return case


def require_awaiting_approval(case: RecoveryCase) -> None:
    if case.status != CaseStatus.APPROVAL_REQUIRED.value:
        raise api_error(409, "NOT_AWAITING_APPROVAL", f"This case is not waiting for approval (status {case.status})")
