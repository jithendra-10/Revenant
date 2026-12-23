"""Email delivery via Resend (spec section 22 / FR-11).

Without an API key the email is only recorded, as "simulated". A failed
delivery raises: services/actions.py then tries again later, with the same
idempotency key, so the customer gets the email once.
"""
import time

import httpx

from app.config import Settings
from app.db.models import RecoveryCase
from app.domain.money import format_money

_URL = "https://api.resend.com/emails"


def hours_left(expires_at: int | None) -> int | None:
    """What to tell the customer. None if the link does not expire."""
    return None if expires_at is None else max(round((expires_at - time.time()) / 3600), 1)


def _render_email(case: RecoveryCase, url: str | None, expires_at: int | None) -> tuple[str, str]:
    amount_formatted = format_money(case.amount, case.currency)
    subject = f"Complete your payment of {amount_formatted}"
    hours = hours_left(expires_at)
    validity = f" (valid for {hours} hours)" if hours else ""
    link_html = (
        f'<p><a href="{url}">Click here to complete payment</a>{validity}.</p>'
        if url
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
    case: RecoveryCase, *, url: str | None, expires_at: int | None, settings: Settings, idempotency_key: str
) -> dict:
    subject, body = _render_email(case, url, expires_at)
    if not settings.resend_api_key:
        return {"status": "simulated", "subject": subject, "reason": "RESEND_API_KEY not configured"}

    response = httpx.post(
        _URL,
        timeout=15.0,
        headers={"Authorization": f"Bearer {settings.resend_api_key}", "Idempotency-Key": idempotency_key},
        json={
            "from": settings.resend_from_email,
            "to": [case.customer_email],
            "subject": subject,
            "html": body,
            "headers": {"List-Unsubscribe": f"<mailto:unsubscribe@example.com?subject=unsubscribe_{case.id}>"},
            "tags": [{"name": "case_id", "value": case.id}, {"name": "pipeline", "value": case.pipeline}],
        },
    )
    if response.is_error:
        raise RuntimeError(f"The email service refused the message ({response.status_code})")
    return {"status": "sent", "subject": subject, "email_id": response.json().get("id")}
