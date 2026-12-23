"""Deterministic Safety Gate (spec section 15). This is the single most
important module in the system: the LLM never implements any of this, and no
financial or customer-contact action may execute without passing it.

All checks are pure functions of authoritative, server-side state -- never
of frontend-supplied or LLM-supplied values.
"""
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone

from app.config import Settings
from app.db.models import RecoveryCase
from app.domain.enums import ACTIONABLE_STATUSES, ACTIONS_BY_PIPELINE, ActionType, BlockReason, PipelineType
from app.domain.money import to_inr_paise
from app.providers.base import PaymentProvider
from app.services.enrichment import MANDATE_INELIGIBLE_STATUSES, is_captured

IST_OFFSET = timedelta(hours=5, minutes=30)

_CONTACT_ACTIONS = {ActionType.SEND_EMAIL_RECOVERY, ActionType.GENERATE_VOICE_MESSAGE, ActionType.CREATE_PAYMENT_LINK}
_QUIET_HOUR_GATED_ACTIONS = {ActionType.SEND_EMAIL_RECOVERY, ActionType.GENERATE_VOICE_MESSAGE}


@dataclass
class SafetyGateResult:
    allowed: bool
    block_reason: BlockReason | None = None
    requires_human_approval: bool = False
    retry_after: datetime | None = None
    checks: dict = field(default_factory=dict)


def _parse_hhmm(value: str) -> time:
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour=hour, minute=minute)


def _as_aware_utc(value: datetime) -> datetime:
    """SQLite drops tzinfo on round-trip even for DateTime(timezone=True)
    columns; Postgres does not. Normalize so age math works on both.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _is_quiet_hours(now_utc: datetime, start_str: str, end_str: str) -> tuple[bool, datetime | None]:
    now_ist = now_utc + IST_OFFSET
    start, end = _parse_hhmm(start_str), _parse_hhmm(end_str)
    current = now_ist.time()

    # Quiet window wraps midnight (e.g. 22:00 -> 08:00).
    in_window = current >= start or current < end if start > end else start <= current < end
    if not in_window:
        return False, None

    next_end_ist = now_ist.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if current >= start:
        next_end_ist += timedelta(days=1)
    retry_after_utc = next_end_ist - IST_OFFSET
    return True, retry_after_utc


def evaluate(
    case: RecoveryCase,
    action: ActionType,
    *,
    provider: PaymentProvider,
    settings: Settings,
    already_approved: bool = False,
    now: datetime | None = None,
) -> SafetyGateResult:
    now = now or datetime.now(timezone.utc)
    checks: dict = {}

    if case.status not in {s.value for s in ACTIONABLE_STATUSES}:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.CASE_NOT_ACTIONABLE, checks=checks)
    checks["case_actionable"] = True

    pipeline = PipelineType(case.pipeline)
    if action not in ACTIONS_BY_PIPELINE.get(pipeline, set()):
        return SafetyGateResult(
            allowed=False, block_reason=BlockReason.ACTION_PIPELINE_MISMATCH, checks=checks
        )
    checks["pipeline_action_compatible"] = True

    payment = provider.fetch_payment(case.payment_id) if case.payment_id else None
    already_captured = is_captured(payment)
    checks["payment_already_captured"] = already_captured
    if already_captured:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.PAYMENT_ALREADY_CAPTURED, checks=checks)

    if case.dispute_flag:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.PAYMENT_IN_DISPUTE, checks=checks)
    checks["dispute_flag"] = False

    if action in _CONTACT_ACTIONS:
        if case.opt_out:
            return SafetyGateResult(allowed=False, block_reason=BlockReason.CUSTOMER_OPTED_OUT, checks=checks)
        checks["opt_out"] = False

        if case.contact_count >= settings.max_contacts_per_case:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.CONTACT_LIMIT_EXCEEDED, checks=checks
            )
        checks["contact_count"] = case.contact_count

    if action in _QUIET_HOUR_GATED_ACTIONS:
        quiet, retry_after = _is_quiet_hours(now, settings.quiet_hours_start, settings.quiet_hours_end)
        checks["quiet_hours"] = quiet
        if quiet:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.QUIET_HOURS, retry_after=retry_after, checks=checks
            )

    if action == ActionType.CREATE_PAYMENT_LINK:
        if case.active_payment_link_id:
            return SafetyGateResult(allowed=False, block_reason=BlockReason.ACTIVE_LINK_EXISTS, checks=checks)
        checks["active_link_exists"] = False

        if payment and case.amount > payment.amount:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.AMOUNT_EXCEEDS_OUTSTANDING, checks=checks
            )
        checks["amount_within_outstanding"] = True

    if action == ActionType.RETRY_MANDATE:
        subscription = provider.fetch_subscription(case.subscription_id) if case.subscription_id else None
        # Unknown to the provider means its state cannot be confirmed.
        if not subscription or subscription.last_charge_paid or subscription.status in MANDATE_INELIGIBLE_STATUSES:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.SUBSCRIPTION_INELIGIBLE, checks=checks
            )
        checks["subscription_eligible_for_retry"] = True

    if case.attempt_count >= settings.max_case_attempts:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.MAX_ATTEMPTS_EXCEEDED, checks=checks)
    checks["attempt_count"] = case.attempt_count

    case_age_hours = (now - _as_aware_utc(case.created_at)).total_seconds() / 3600.0
    if case_age_hours > settings.case_max_age_hours:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.CASE_EXPIRED, checks=checks)
    checks["case_age_hours"] = round(case_age_hours, 2)

    if case.recoverability_score is not None and case.recoverability_score < settings.confidence_abstain_threshold:
        return SafetyGateResult(
            allowed=False, block_reason=BlockReason.CONFIDENCE_BELOW_THRESHOLD, checks=checks
        )
    checks["recoverability_score"] = case.recoverability_score

    amount_inr = to_inr_paise(case.amount, case.currency)
    if not already_approved and (amount_inr is None or amount_inr > settings.approval_threshold_paise):
        return SafetyGateResult(
            allowed=False,
            block_reason=BlockReason.APPROVAL_REQUIRED,
            requires_human_approval=True,
            checks=checks,
        )
    checks["approval_threshold_ok"] = True

    return SafetyGateResult(allowed=True, checks=checks)
