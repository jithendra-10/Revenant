"""Pipeline B orchestration (spec sections 7.3, 10): checkout abandonment.

Providers do not reliably announce an order that is never paid, so detection is
scan-based: track orders locally (TrackedOrder), then periodically check
(services/maintenance.py) which ones are still unpaid past the abandonment window.
"""
import logging

from sqlalchemy.orm import Session

from app.db.models import RecoveryCase, TrackedOrder
from app.db.repositories import order_key, record_audit, transition_case
from app.domain.enums import ActionType, AuditEventType, CaseStatus, PipelineType
from app.ml import pipeline_b_model
from app.ml.features import build_pipeline_b_features
from app.pipelines import base as pipeline_base
from app.pipelines import payment_failure
from app.providers.base import EventKind, PaymentEvent
from app.providers.registry import get_provider
from app.services import expected_value
from app.services.enrichment import enrich_checkout_abandonment

logger = logging.getLogger(__name__)


def check_order(db: Session, tracked_id: str) -> tuple[str | None, bool]:
    """Look at one order from the watchlist: skip it if it is paid, hand it to
    Pipeline A if a payment failed, else open a CHECKOUT_ABANDONMENT case.
    Returns the case id, and whether this pipeline just opened that case."""
    tracked = db.get(TrackedOrder, tracked_id, populate_existing=True)
    if tracked.scan_status != "PENDING":
        return None, False  # another worker was faster
    context = enrich_checkout_abandonment(get_provider(tracked.provider), order_id=tracked.order_id)

    if context.already_paid:
        tracked.scan_status = "SKIPPED_PAID"
        return None, False

    if context.failed_payment is not None:
        tracked.scan_status = "HANDED_OFF_TO_A"
        payment = context.failed_payment
        # Returns the existing case if the webhook already created one.
        case = payment_failure.handle_payment_failed(
            db,
            PaymentEvent(
                provider=tracked.provider,
                event_id=f"scan_{tracked.id}",
                event_type="abandonment_scan",
                kind=EventKind.PAYMENT_FAILED,
                payment_id=payment.id,
                order_id=tracked.order_id,
                amount=payment.amount,
                currency=payment.currency,
                payment_method=payment.method,
                instrument=payment.instrument,
                failure=payment.failure,
                customer_email=payment.customer_email or tracked.customer_email,
                customer_phone=payment.customer_phone or tracked.customer_phone,
            ),
        )
        tracked.case_id = case.id if case else None
        return tracked.case_id, False

    case = _create_case_and_diagnose(db, tracked)
    tracked.scan_status = "CASE_CREATED"
    tracked.case_id = case.id
    return case.id, True


def _create_case_and_diagnose(db: Session, tracked: TrackedOrder) -> RecoveryCase:
    case = pipeline_base.open_case(
        db,
        dedupe_key=order_key(tracked.provider, tracked.order_id),
        pipeline=PipelineType.CHECKOUT_ABANDONMENT.value,
        provider=tracked.provider,
        order_id=tracked.order_id,
        amount=tracked.amount,
        currency=tracked.currency,
        customer_email=tracked.customer_email,
        customer_phone=tracked.customer_phone,
    )
    run_diagnosis(db, case)
    return case


def run_diagnosis(db: Session, case: RecoveryCase) -> RecoveryCase:
    """DETECTED -> ENRICHED -> DIAGNOSED -> ACTION_PROPOSED."""
    transition_case(db, case, CaseStatus.ENRICHED)

    features = build_pipeline_b_features(
        order_created_at=case.created_at,
        amount=case.amount,
        currency=case.currency,
        has_customer_email=bool(case.customer_email),
    )
    result = pipeline_b_model.score(features)
    case.recoverability_score = result.score
    case.confidence = result.score
    case.model_version = result.model_version
    case.failure_category = "CHECKOUT_ABANDONED"

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.MODEL_SCORED,
        metadata={
            "score": result.score,
            "model_version": result.model_version,
            "missing_features": result.missing_features,
        },
    )

    transition_case(db, case, CaseStatus.DIAGNOSED)

    # Pipeline B always proposes the same bundle (link + email); there's no
    # root-cause branching like Pipeline A, so we go straight to EV scoring.
    valuation = expected_value.evaluate_action(
        ActionType.CREATE_PAYMENT_LINK,
        recoverability_score=result.score,
        outstanding_amount=case.amount,
        currency=case.currency,
    )
    case.recommended_action = ActionType.CREATE_PAYMENT_LINK.value
    case.expected_net_value = valuation.expected_net_value
    case.alternatives_considered = []

    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.ACTION_PROPOSED,
        metadata={"action": case.recommended_action, "expected_net_value": valuation.expected_net_value},
    )
    transition_case(db, case, CaseStatus.ACTION_PROPOSED)
    db.flush()

    pipeline_base.execute_with_receipt(db, case)
    return case
