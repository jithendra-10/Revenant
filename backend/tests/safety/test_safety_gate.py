"""Safety Gate unit tests (spec section 20.2, T-SG-01..10)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.config import get_settings
from app.db.models import RecoveryCase
from app.domain.enums import ActionType, BlockReason, CaseStatus, PipelineType
from app.providers.base import PaymentProvider
from app.providers.registry import get_provider, get_simulator
from app.providers.simulated import SimulatedFailure
from app.services import safety_gate


def make_case(**overrides) -> RecoveryCase:
    defaults = dict(
        id="case_test_001",
        pipeline=PipelineType.PAYMENT_FAILURE.value,
        status="ACTION_PROPOSED",
        payment_id="pay_test_001",
        amount=480000,
        currency="INR",
        recoverability_score=0.82,
        contact_count=0,
        attempt_count=0,
        opt_out=False,
        dispute_flag=False,
        active_payment_link_id=None,
        created_at=datetime.now(timezone.utc),
    )
    defaults.update(overrides)
    return RecoveryCase(**defaults)


def make_provider(payment_id: str, *, status: str = "failed", amount: int = 480000) -> PaymentProvider:
    simulator = get_simulator("razorpay")
    if status == "captured":
        simulator.pay(payment_id=payment_id, amount=amount, currency="INR")
    else:
        simulator.fail_payment(
            SimulatedFailure("otp_not_completed"), payment_id=payment_id, amount=amount, currency="INR"
        )
    return get_provider("razorpay")


DAYTIME_UTC = datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc)  # 10:30 IST


def test_sg01_blocks_already_captured_payment():
    case = make_case()
    provider = make_provider(case.payment_id, status="captured")
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.PAYMENT_ALREADY_CAPTURED


def test_sg02_blocks_contact_limit_exceeded():
    case = make_case(contact_count=2)
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case, ActionType.SEND_EMAIL_RECOVERY, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.CONTACT_LIMIT_EXCEEDED


def test_sg03_blocks_opted_out_customer():
    case = make_case(opt_out=True)
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case, ActionType.SEND_EMAIL_RECOVERY, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.CUSTOMER_OPTED_OUT


def test_sg04_blocks_during_quiet_hours():
    case = make_case()
    provider = make_provider(case.payment_id)
    quiet_now = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)  # 23:30 IST
    result = safety_gate.evaluate(
        case,
        ActionType.SEND_EMAIL_RECOVERY,
        provider=provider,
        settings=get_settings().model_copy(update={"quiet_hours_start": "22:00", "quiet_hours_end": "08:00"}),
        now=quiet_now,
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.QUIET_HOURS
    assert result.retry_after is not None


def test_sg05_blocks_duplicate_active_link():
    case = make_case(active_payment_link_id="plink_test_123")
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.ACTIVE_LINK_EXISTS


def test_sg06_requires_approval_for_high_value_case():
    case = make_case(amount=1500000, recoverability_score=0.82)
    provider = make_provider(case.payment_id, amount=1500000)
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.APPROVAL_REQUIRED
    assert result.requires_human_approval is True


def test_sg07_blocks_low_confidence_case():
    case = make_case(recoverability_score=0.35)
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.CONFIDENCE_BELOW_THRESHOLD


def test_sg08_permits_auto_execution_for_eligible_case():
    case = make_case()
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is True
    assert result.block_reason is None


def test_sg09_blocks_disputed_payment():
    case = make_case(dispute_flag=True)
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.PAYMENT_IN_DISPUTE


def test_sg10_blocks_link_amount_exceeding_outstanding():
    case = make_case(amount=600000)
    provider = make_provider(case.payment_id, amount=500000)
    result = safety_gate.evaluate(
        case, ActionType.CREATE_PAYMENT_LINK, provider=provider, settings=get_settings(), now=DAYTIME_UTC
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.AMOUNT_EXCEEDS_OUTSTANDING


NOT_ACTIONABLE = [s for s in CaseStatus if s not in {CaseStatus.ACTION_PROPOSED, CaseStatus.ACTION_APPROVED}]


@pytest.mark.parametrize("status", NOT_ACTIONABLE)
def test_sg11_blocks_cases_that_are_not_ready_to_act(status):
    case = make_case(status=status.value)
    provider = make_provider(case.payment_id)
    result = safety_gate.evaluate(
        case,
        ActionType.CREATE_PAYMENT_LINK,
        provider=provider,
        settings=get_settings(),
        already_approved=True,
        now=DAYTIME_UTC,
    )
    assert result.allowed is False
    assert result.block_reason == BlockReason.CASE_NOT_ACTIONABLE
