"""Cases API (spec section 26)."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import api_error, get_case_or_404, require_awaiting_approval
from app.api.security import may_approve, may_operate
from app.api.serializers import audit_to_dict, case_detail_to_dict, case_to_dict
from app.db.models import AuditLog
from app.db.repositories import (
    latest_receipt_for_case,
    latest_receipt_ids,
    list_actions_for_case,
    list_cases,
    record_audit,
    transition_case,
)
from app.db.session import get_db
from app.domain.enums import AuditEventType, BlockReason, CaseStatus, PipelineType
from app.monitoring import request_id
from app.pipelines import base as pipeline_base
from app.pipelines import checkout_abandonment, mandate_failure, payment_failure
from app.services import actions, recheck
from app.services import approval as approval_service
from app.services.auth import CurrentUser

router = APIRouter(prefix="/cases", tags=["cases"])


class ReasonRequest(BaseModel):
    reason: str | None = None


def _request_id() -> str | None:
    return request_id.get()


def _commit_and_run(db: Session, case_id: str) -> None:
    """Save the decision, then carry out what it queued."""
    db.commit()
    actions.run_case_actions(db, case_id)
    db.expire_all()


def _requested(db: Session, case_id: str, user: CurrentUser, request: str) -> None:
    """The system carries this out under its own name, so note who asked."""
    record_audit(
        db,
        case_id=case_id,
        event_type=AuditEventType.MANUAL_REQUEST,
        actor=user.username,
        metadata={"request": request},
    )


def _case_events(db: Session, case_id: str) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.case_id == case_id).order_by(AuditLog.timestamp.asc())
    return list(db.scalars(stmt))


@router.get("")
def get_cases(pipeline: str | None = None, status: str | None = None, db: Session = Depends(get_db)):
    cases = list_cases(db, pipeline=pipeline, status=status)
    receipt_ids = latest_receipt_ids(db, [c.id for c in cases])
    return {
        "data": [case_to_dict(c, receipt_id=receipt_ids.get(c.id)) for c in cases],
        "meta": {"request_id": _request_id(), "count": len(cases)},
    }


@router.get("/{case_id}")
def get_case_detail(case_id: str, db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    data = case_detail_to_dict(
        case,
        events=_case_events(db, case_id),
        actions=list_actions_for_case(db, case_id),
        receipt=latest_receipt_for_case(db, case_id),
    )
    return {"data": data, "meta": {"request_id": _request_id()}}


@router.get("/{case_id}/events")
def get_case_events(case_id: str, db: Session = Depends(get_db)):
    get_case_or_404(db, case_id)
    return {"data": [audit_to_dict(e) for e in _case_events(db, case_id)], "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/recommend")
def recommend(case_id: str, user: CurrentUser = Depends(may_operate), db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    _requested(db, case_id, user, "recommend")
    if case.pipeline == PipelineType.PAYMENT_FAILURE.value:
        payment_failure.run_diagnosis(db, case)
    elif case.pipeline == PipelineType.CHECKOUT_ABANDONMENT.value:
        checkout_abandonment.run_diagnosis(db, case)
    elif case.pipeline == PipelineType.MANDATE_FAILURE.value:
        mandate_failure.run_diagnosis(db, case)
    else:
        raise api_error(400, "UNSUPPORTED_PIPELINE", f"{case.pipeline} is not implemented")
    _commit_and_run(db, case_id)
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/execute")
def execute(case_id: str, user: CurrentUser = Depends(may_operate), db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    result = pipeline_base.execute_case(db, case, actor=user.username)
    _commit_and_run(db, case_id)  # keeps the audit row even when the gate refused
    if result["status"] == "no_action_proposed" or result.get("block_reason") == BlockReason.CASE_NOT_ACTIONABLE.value:
        raise api_error(409, "CASE_NOT_ACTIONABLE", f"No action can run while the case is {case.status}")
    return {"data": {"case": case_to_dict(case), "execution": result}, "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/approve")
def approve(
    case_id: str, body: ReasonRequest, user: CurrentUser = Depends(may_approve), db: Session = Depends(get_db)
):
    case = get_case_or_404(db, case_id)
    require_awaiting_approval(case)
    result = approval_service.approve_case(db, case, actor=user.username, reason=body.reason)
    _commit_and_run(db, case_id)
    return {"data": {"case": case_to_dict(case), "approval": result}, "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/reject")
def reject(
    case_id: str, body: ReasonRequest, user: CurrentUser = Depends(may_approve), db: Session = Depends(get_db)
):
    case = get_case_or_404(db, case_id)
    require_awaiting_approval(case)
    approval_service.reject_case(db, case, actor=user.username, reason=body.reason)
    db.commit()
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/stop")
def stop(
    case_id: str,
    body: ReasonRequest = ReasonRequest(),
    user: CurrentUser = Depends(may_operate),
    db: Session = Depends(get_db),
):
    case = get_case_or_404(db, case_id)
    transition_case(db, case, CaseStatus.STOPPED, actor=user.username, metadata={"reason": body.reason})
    _commit_and_run(db, case_id)
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/recheck")
def recheck_payment(
    case_id: str, user: CurrentUser = Depends(may_operate), db: Session = Depends(get_db)
):
    """Asks the provider whether the money has arrived, in case a webhook was missed."""
    case = get_case_or_404(db, case_id)
    _requested(db, case_id, user, "recheck")
    if case.status != CaseStatus.SUPPRESSED.value:
        recheck.recheck_case(db, case)
    _commit_and_run(db, case_id)
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}
