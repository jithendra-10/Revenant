"""Cases API (spec section 26)."""
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import api_error, get_case_or_404, require_awaiting_approval
from app.api.serializers import audit_to_dict, case_detail_to_dict, case_to_dict
from app.db.models import AuditLog
from app.db.repositories import (
    latest_receipt_for_case,
    latest_receipt_ids,
    list_actions_for_case,
    list_cases,
    transition_case,
)
from app.db.session import get_db
from app.domain.enums import TERMINAL_STATUSES, BlockReason, CaseStatus, PipelineType
from app.pipelines import base as pipeline_base
from app.pipelines import checkout_abandonment, mandate_failure, payment_failure
from app.providers.base import EventKind, PaymentEvent
from app.providers.registry import get_provider
from app.services import approval as approval_service
from app.services import outcome
from app.services.enrichment import enrich_mandate_failure, is_captured

router = APIRouter(prefix="/cases", tags=["cases"])


class ApproveRequest(BaseModel):
    actor: str = "operator"
    reason: str | None = None


class RejectRequest(BaseModel):
    actor: str = "operator"
    reason: str | None = None


class StopRequest(BaseModel):
    actor: str = "operator"
    reason: str | None = None


def _request_id() -> str:
    return uuid.uuid4().hex[:12]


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
def recommend(case_id: str, db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    if case.pipeline == PipelineType.PAYMENT_FAILURE.value:
        payment_failure.run_diagnosis(db, case)
    elif case.pipeline == PipelineType.CHECKOUT_ABANDONMENT.value:
        checkout_abandonment.run_diagnosis(db, case)
    elif case.pipeline == PipelineType.MANDATE_FAILURE.value:
        mandate_failure.run_diagnosis(db, case)
    else:
        raise api_error(400, "UNSUPPORTED_PIPELINE", f"{case.pipeline} is not implemented")
    db.commit()
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/execute")
def execute(case_id: str, db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    result = pipeline_base.execute_case_for_pipeline(db, case, actor="operator")
    db.commit()  # keeps the audit row even when the gate refused
    if result["status"] == "conflict":
        raise api_error(409, "EXECUTION_IN_PROGRESS", result["message"])
    if result["status"] == "no_action_proposed" or result.get("block_reason") == BlockReason.CASE_NOT_ACTIONABLE.value:
        raise api_error(409, "CASE_NOT_ACTIONABLE", f"No action can run while the case is {case.status}")
    return {"data": {"case": case_to_dict(case), "execution": result}, "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/approve")
def approve(case_id: str, body: ApproveRequest, db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    require_awaiting_approval(case)
    result = approval_service.approve_case(db, case, actor=body.actor, reason=body.reason)
    db.commit()
    return {"data": {"case": case_to_dict(case), "approval": result}, "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/reject")
def reject(case_id: str, body: RejectRequest, db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    require_awaiting_approval(case)
    approval_service.reject_case(db, case, actor=body.actor, reason=body.reason)
    db.commit()
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/stop")
def stop(case_id: str, body: StopRequest = StopRequest(), db: Session = Depends(get_db)):
    case = get_case_or_404(db, case_id)
    transition_case(db, case, CaseStatus.STOPPED, actor=body.actor, metadata={"reason": body.reason})
    db.commit()
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}


@router.post("/{case_id}/recheck")
def recheck(case_id: str, db: Session = Depends(get_db)):
    """Asks the provider whether the money has arrived, in case a webhook was missed."""
    case = get_case_or_404(db, case_id)
    provider = get_provider(case.provider)
    checked = {"provider": case.provider, "event_id": f"recheck_{_request_id()}", "event_type": "recheck"}
    verified_by = f"{case.provider}_api"

    if case.status in {s.value for s in TERMINAL_STATUSES}:
        pass
    elif case.pipeline == PipelineType.MANDATE_FAILURE.value:
        context = enrich_mandate_failure(provider, subscription_id=case.subscription_id)
        if context.already_recovered:
            subscription = context.subscription
            event = PaymentEvent(
                **checked,
                kind=EventKind.SUBSCRIPTION_CHARGED,
                payment_id=subscription.last_payment_id,
                subscription_id=case.subscription_id,
                amount=subscription.amount,
                currency=subscription.currency,
            )
            outcome.handle_subscription_charged(db, event, verified_by=verified_by)
    else:
        payment = provider.fetch_payment(case.payment_id) if case.payment_id else None
        if not is_captured(payment) and case.order_id:
            # The customer may have paid the order with another payment.
            payment = next((p for p in provider.find_payments_for_order(case.order_id) if is_captured(p)), None)
        if is_captured(payment):
            event = PaymentEvent(
                **checked,
                kind=EventKind.PAYMENT_CAPTURED,
                payment_id=payment.id,
                case_id=case.id,
                amount=payment.amount,
                currency=payment.currency,
            )
            outcome.handle_payment_captured(db, event, verified_by=verified_by)
    db.commit()
    return {"data": case_to_dict(case), "meta": {"request_id": _request_id()}}
