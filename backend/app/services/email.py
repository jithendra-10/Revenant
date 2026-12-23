"""Email delivery via Resend (spec section 22 / FR-11).

Falls back to a recorded simulation when no API key is configured so demo
mode never hard-fails on a missing credential. Delivery failures are
recorded but never raised past the caller -- Safety Gate outcomes are what
control the case, not notification transport health.
"""
import logging

from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import RecoveryCase
from app.db.repositories import record_action
from app.domain.money import format_money
from app.providers.base import PaymentLink
from app.services.payment_links import hours_left

logger = logging.getLogger(__name__)


def _render_email(case: RecoveryCase, link: PaymentLink | None) -> tuple[str, str]:
    amount_formatted = format_money(case.amount, case.currency)
    subject = f"Complete your payment of {amount_formatted}"
    hours = hours_left(link) if link else None
    validity = f" (valid for {hours} hours)" if hours else ""
    link_html = (
        f'<p><a href="{link.url}">Click here to complete payment</a>{validity}.</p>'
        if link
        else "<p>Please try an alternate payment method to complete your purchase.</p>"
    )
    body = (
        f"<p>Your payment of {amount_formatted} did not complete.</p>"
        f"{link_html}"
        f'<p>If you no longer wish to receive these emails, '
        f'<a href="mailto:unsubscribe@example.com?subject=unsubscribe_{case.id}">unsubscribe</a>.</p>'
    )
    return subject, body


def send_recovery_email(
    db: Session, case: RecoveryCase, *, link: PaymentLink | None, settings: Settings
) -> dict:
    subject, body = _render_email(case, link)

    if not settings.resend_api_key:
        result = {"status": "simulated", "reason": "RESEND_API_KEY not configured"}
        record_action(
            db,
            case_id=case.id,
            action_type="SEND_EMAIL_RECOVERY",
            status="simulated",
            payload={"subject": subject},
            result=result,
        )
        case.contact_count += 1
        db.flush()
        return result

    try:
        import resend

        resend.api_key = settings.resend_api_key
        response = resend.Emails.send(
            {
                "from": settings.resend_from_email,
                "to": [case.customer_email],
                "subject": subject,
                "html": body,
                "headers": {
                    "List-Unsubscribe": f"<mailto:unsubscribe@example.com?subject=unsubscribe_{case.id}>"
                },
                "tags": [
                    {"name": "case_id", "value": case.id},
                    {"name": "pipeline", "value": case.pipeline},
                ],
            }
        )
        email_id = response.get("id") if isinstance(response, dict) else None
        result = {"status": "sent", "email_id": email_id}
        record_action(
            db,
            case_id=case.id,
            action_type="SEND_EMAIL_RECOVERY",
            status="sent",
            external_ref=email_id,
            payload={"subject": subject},
            result=result,
        )
        case.contact_count += 1
        db.flush()
        return result
    except Exception as exc:  # noqa: BLE001 - transport failures must not raise
        logger.exception("Resend email delivery failed for case %s", case.id)
        result = {"status": "failed", "error": str(exc)}
        record_action(
            db,
            case_id=case.id,
            action_type="SEND_EMAIL_RECOVERY",
            status="failed",
            payload={"subject": subject},
            result=result,
        )
        db.flush()
        return result
