"""Ask the provider whether a case has been paid, in case a webhook was missed."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ActionRecord, RecoveryCase
from app.domain.enums import TERMINAL_STATUSES, ActionType, CaseStatus, PipelineType
from app.providers.base import EventKind, PaymentEvent
from app.providers.registry import get_provider
from app.services import outcome
from app.services.enrichment import enrich_mandate_failure, is_captured


def find_payment_event(db: Session, case: RecoveryCase, *, link_id: str | None = None) -> PaymentEvent | None:
    """The payment the provider knows about, as the event we should have got.
    A closed case can only still be paid through a link we sent."""
    provider = get_provider(case.provider)
    common = {"provider": case.provider, "event_id": f"recheck_{uuid.uuid4().hex[:12]}", "event_type": "recheck"}

    link_ids = [link_id] if link_id else _links_of(db, case)
    payment = next((p for i in link_ids if (p := provider.fetch_link_payment(i))), None)
    through_link = payment is not None
    if payment is None and CaseStatus(case.status) in TERMINAL_STATUSES:
        return None

    if payment is None and case.pipeline == PipelineType.MANDATE_FAILURE.value:
        context = enrich_mandate_failure(provider, subscription_id=case.subscription_id)
        if not context.already_recovered:
            return None
        subscription = context.subscription
        return PaymentEvent(
            **common,
            kind=EventKind.SUBSCRIPTION_CHARGED,
            payment_id=subscription.last_payment_id,
            subscription_id=case.subscription_id,
            invoice_id=case.invoice_id,
            amount=subscription.amount,
            currency=subscription.currency,
        )

    if payment is None and case.payment_id:
        payment = provider.fetch_payment(case.payment_id)
    if not is_captured(payment) and case.order_id:
        # The customer may have paid the order with another payment.
        payment = next((p for p in provider.find_payments_for_order(case.order_id) if is_captured(p)), None)
    if not is_captured(payment):
        return None
    return PaymentEvent(
        **common,
        kind=EventKind.PAYMENT_CAPTURED,
        payment_id=payment.id,
        order_id=case.order_id,
        case_id=case.id if through_link else None,
        amount=payment.amount,
        currency=payment.currency,
    )


def _links_of(db: Session, case: RecoveryCase) -> list[str]:
    links = select(ActionRecord.external_ref).where(
        ActionRecord.case_id == case.id,
        ActionRecord.action_type == ActionType.CREATE_PAYMENT_LINK.value,
        ActionRecord.external_ref.is_not(None),
    )
    return list(db.scalars(links))


def recheck_case(db: Session, case: RecoveryCase, *, link_id: str | None = None) -> bool:
    """True if a payment was found."""
    event = find_payment_event(db, case, link_id=link_id)
    if event is None:
        return False
    verified_by = f"{case.provider}_api"
    if event.kind == EventKind.SUBSCRIPTION_CHARGED:
        outcome.handle_subscription_charged(db, event, verified_by=verified_by)
    else:
        outcome.handle_payment_captured(db, event, verified_by=verified_by)
    return True
