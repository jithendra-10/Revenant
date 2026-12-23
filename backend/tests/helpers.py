"""Shared by the money-safety tests: drive the app through signed webhooks and
look at the database directly."""
from sqlalchemy import func, select

from app.db.models import ActionRecord, RecoveryCase
from app.ingestion.events import process_event, receive_event
from app.providers.base import DisputeState
from app.providers.registry import get_provider, get_simulator
from app.providers.simulated import SimulatedFailure, Webhook
from app.services import books

OTP = SimulatedFailure("otp_not_completed")
LOW_BALANCE = SimulatedFailure("insufficient_balance")
EXPIRED = SimulatedFailure("expired_card")
EMAIL = "customer@example.com"

__all__ = ["DisputeState", "EMAIL", "EXPIRED", "LOW_BALANCE", "OTP"]


def money(name: str) -> dict:
    """An amount below the approval limit, in the provider's usual currency."""
    usd = get_simulator(name).default_currency == "USD"
    return {"amount": 4800, "currency": "USD"} if usd else {"amount": 480000, "currency": "INR"}


def store(db, name: str, webhook: Webhook) -> str:
    """Receive a webhook without processing it. Returns the queue id."""
    provider = get_provider(name)
    assert provider.verify_webhook(webhook.body, webhook.headers)
    stored, _ = receive_event(db, provider.parse_event(webhook.body, webhook.headers), payload={})
    return stored.id


def deliver(db, name: str, webhook: Webhook) -> str:
    stored_id = store(db, name, webhook)
    process_event(db, stored_id)
    return stored_id


def only_case(db) -> RecoveryCase:
    db.expire_all()
    [case] = db.scalars(select(RecoveryCase))
    return case


def actions_of(db, action_type: str) -> list[ActionRecord]:
    db.expire_all()
    return list(
        db.scalars(
            select(ActionRecord).where(ActionRecord.action_type == action_type).order_by(ActionRecord.created_at)
        )
    )


def failed_case(db, name: str, **fields) -> RecoveryCase:
    webhook = get_simulator(name).fail_payment(OTP, **{**money(name), "email": EMAIL, **fields})
    deliver(db, name, webhook)
    db.expire_all()
    return db.scalar(select(RecoveryCase).order_by(RecoveryCase.created_at.desc()).limit(1))


def paid_case(db, name: str, **fields) -> RecoveryCase:
    case = failed_case(db, name, **fields)
    link = case.active_payment_link_id
    deliver(
        db,
        name,
        get_simulator(name).pay_link(link, amount=case.amount, currency=case.currency, case_id=case.id),
    )
    db.expire_all()
    assert case.status == "RECOVERED"
    return case


def subscription_case_with_link(db, name: str, subscription_id: str = "SUB1", **fields) -> RecoveryCase:
    """A failed charge that the provider has given up on, so we sent a link."""
    simulator = get_simulator(name)
    failed = simulator.fail_subscription(LOW_BALANCE, **money(name), subscription_id=subscription_id, **fields)
    deliver(db, name, failed)
    deliver(db, name, simulator.stop_subscription(subscription_id))
    db.expire_all()
    case = db.scalar(select(RecoveryCase).where(RecoveryCase.subscription_id == subscription_id))
    assert case.status == "PAYMENT_PENDING" and case.active_payment_link_id
    return case


def assert_balanced(db) -> None:
    sums: dict[str, int] = {}
    for currency, _account, amount in books.account_balances(db):
        sums[currency] = sums.get(currency, 0) + amount
    assert set(sums.values()) <= {0}
    assert books.unbalanced_transactions(db) == []


def count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))
