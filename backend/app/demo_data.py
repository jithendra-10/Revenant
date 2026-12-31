"""Sample cases for an empty demo, so that a visitor has something to look at.

Nothing is written to the tables directly. The simulated providers send signed
webhooks, which go through the same checks, rules and ledger as any other, and
the times are the real ones. Switched on with DEMO_DATA=true.
"""
import logging
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import demo
from app.config import get_settings
from app.db.models import RecoveryCase
from app.domain.enums import CaseStatus
from app.providers.base import DisputeState
from app.services import actions, approval

logger = logging.getLogger(__name__)

APPROVER = "demo-approver"


def _failed(db: Session, provider: str, amount: int, reason: str, method: str = "card", **more) -> str:
    body = demo.ReplayPaymentFailedRequest(
        provider=provider, amount=amount, error_reason=reason, method=method, **more
    )
    return demo.replay_payment_failed(body, db)["data"]["case_id"]


def _subscription(db: Session, provider: str, amount: int, reason: str) -> str:
    body = demo.MandateFailedRequest(provider=provider, amount=amount, error_reason=reason)
    return demo.replay_mandate_failed(body, db)["data"]["case_id"]


def _pay(db: Session, case_id: str) -> str:
    demo.simulate_case_payment(case_id, db)
    return case_id


def _decide(db: Session, case_id: str, *, approve: bool) -> str:
    case = db.get(RecoveryCase, case_id, populate_existing=True)
    if case.status != CaseStatus.APPROVAL_REQUIRED.value:
        raise RuntimeError(f"Expected {case_id} to wait for an approver, but it is {case.status}")
    decide = approval.approve_case if approve else approval.reject_case
    decide(db, case, actor=APPROVER, reason="Sample data")
    db.commit()
    actions.run_case_actions(db, case_id)
    return case_id


def _checkouts(db: Session) -> None:
    for provider, amount in (("razorpay", 349_900), ("stripe", 6_400), ("razorpay", 129_900)):
        demo.create_order(demo.CreateOrderRequest(provider=provider, amount=amount), db)
    created = demo.run_scanner(demo.RunScannerRequest(), db)["data"]["cases_created"]
    _pay(db, created[0])


# Amounts are in the smallest unit: paise for Razorpay, cents for the others.
# The console lists the newest first, so the cases worth opening come last.
_STEPS: tuple[Callable[[Session], object], ...] = (
    lambda db: _pay(db, _failed(db, "razorpay", 249_900, "otp_not_completed", "upi")),
    lambda db: _pay(db, _failed(db, "stripe", 4_900, "insufficient_balance")),
    lambda db: _failed(db, "razorpay", 89_900, "gateway_error", "netbanking"),
    lambda db: _failed(db, "paypal", 3_500, "expired_card"),
    _checkouts,
    lambda db: _pay(db, _subscription(db, "razorpay", 99_900, "expired_card")),
    lambda db: _subscription(db, "stripe", 2_900, "insufficient_balance"),
    # Paid, and then partly refunded.
    lambda db: demo.simulate_refund(
        _pay(db, _failed(db, "razorpay", 620_000, "otp_not_completed")), demo.RefundRequest(amount=120_000), db
    ),
    # Paid, and then disputed by the customer.
    lambda db: demo.simulate_dispute(
        _pay(db, _failed(db, "stripe", 7_500, "otp_not_completed")), demo.DisputeRequest(state=DisputeState.OPEN), db
    ),
    # Large amounts: one approved and paid, one rejected, two still waiting.
    lambda db: _pay(db, _decide(db, _failed(db, "razorpay", 2_450_000, "otp_not_completed"), approve=True)),
    lambda db: _decide(db, _failed(db, "paypal", 64_000, "insufficient_balance"), approve=False),
    lambda db: _failed(db, "stripe", 125_000, "otp_not_completed"),
    lambda db: _failed(db, "razorpay", 4_800_000, "insufficient_balance", "netbanking"),
    # A card that its bank reports as stolen.
    lambda db: _failed(db, "stripe", 15_900, "stolen_card"),
    lambda db: _failed(db, "razorpay", 480_000, "otp_not_completed", "upi"),
)


def fill_if_empty(db: Session) -> int:
    """How many steps were done: 0 unless this is an empty demo that wants them."""
    settings = get_settings()
    if not (settings.demo_mode and settings.demo_data) or db.scalar(select(RecoveryCase.id).limit(1)):
        return 0
    done = 0
    for number, step in enumerate(_STEPS, 1):
        try:
            step(db)
            done += 1
        except Exception:  # noqa: BLE001 - the demo also works with fewer samples
            db.rollback()
            logger.exception("Sample %s could not be made", number)
    logger.info("Made %s of %s samples for the demo", done, len(_STEPS))
    return done
