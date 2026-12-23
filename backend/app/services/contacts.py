"""How often one customer has been contacted, across all of their cases."""
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import CustomerContact
from app.services.safety_gate import ContactHistory


def _key(email: str) -> str:
    return email.strip().lower()


def recent_contacts(db: Session, email: str, now: datetime) -> ContactHistory:
    sent = list(
        db.scalars(
            select(CustomerContact.created_at)
            .where(CustomerContact.customer_key == _key(email), CustomerContact.created_at > now - timedelta(hours=24))
            .order_by(CustomerContact.created_at)
        )
    )
    return ContactHistory(count=len(sent), oldest=sent[0], latest=sent[-1]) if sent else ContactHistory()


def find_reservation(db: Session, action_id: str) -> CustomerContact | None:
    return db.scalar(select(CustomerContact).where(CustomerContact.action_id == action_id))


def reserve_contact(db: Session, email: str, action_id: str, now: datetime) -> bool:
    """Commits. False if another worker is contacting this customer right now;
    the caller must then check the limits again."""
    key = _key(email)
    last = db.scalar(select(func.max(CustomerContact.number)).where(CustomerContact.customer_key == key)) or 0
    db.add(CustomerContact(customer_key=key, number=last + 1, action_id=action_id, created_at=now))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def release_contact(db: Session, action_id: str) -> None:
    """The message was never sent, so it must not count."""
    reservation = find_reservation(db, action_id)
    if reservation:
        db.delete(reservation)
