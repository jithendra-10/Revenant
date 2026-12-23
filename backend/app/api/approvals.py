"""Approval Center API (spec section 26; frontend spec Screen 4).

GET  /approvals          -- list cases awaiting human sign-off
POST /approvals/{id}/approve -- an approver grants approval
POST /approvals/{id}/reject  -- an approver rejects, which stops the case
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.common import get_case_or_404, require_awaiting_approval
from app.api.security import may_approve
from app.api.serializers import case_to_dict
from app.db.repositories import list_cases
from app.db.session import get_db
from app.domain.enums import CaseStatus
from app.services import actions
from app.services import approval as approval_service
from app.services.auth import CurrentUser

router = APIRouter(prefix="/approvals", tags=["approvals"])


class ApproveRequest(BaseModel):
    note: str | None = None
    reason: str | None = None


class RejectRequest(BaseModel):
    reason: str | None = None


@router.get("")
def list_pending_approvals(db: Session = Depends(get_db)):
    cases = list_cases(db, status=CaseStatus.APPROVAL_REQUIRED.value)
    return {"data": [case_to_dict(c) for c in cases], "meta": {"count": len(cases)}}


@router.post("/{case_id}/approve")
def approve_case(
    case_id: str, body: ApproveRequest, user: CurrentUser = Depends(may_approve), db: Session = Depends(get_db)
):
    case = get_case_or_404(db, case_id)
    require_awaiting_approval(case)
    result = approval_service.approve_case(db, case, actor=user.username, reason=body.note or body.reason)
    db.commit()
    actions.run_case_actions(db, case_id)
    db.expire_all()
    return {"data": {"case": case_to_dict(case), "approval": result}, "meta": {}}


@router.post("/{case_id}/reject")
def reject_case(
    case_id: str, body: RejectRequest, user: CurrentUser = Depends(may_approve), db: Session = Depends(get_db)
):
    case = get_case_or_404(db, case_id)
    require_awaiting_approval(case)
    approval_service.reject_case(db, case, actor=user.username, reason=body.reason)
    db.commit()
    return {"data": case_to_dict(case), "meta": {}}
