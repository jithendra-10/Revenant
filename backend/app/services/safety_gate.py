"""Deterministic Safety Gate (spec section 15). This is the single most
important module in the system: the LLM never implements any of this, and no
financial or customer-contact action may execute without passing it.

All checks are pure functions of authoritative, server-side state -- never
of frontend-supplied or LLM-supplied values.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.db.models import RecoveryCase
from app.domain.enums import (
    ACTIONABLE_STATUSES,
    ACTIONS_BY_PIPELINE,
    IN_PROGRESS_STATUSES,
    ActionType,
    BlockReason,
    PipelineType,
    RiskLevel,
)
from app.domain.money import to_inr_paise
from app.domain.timezones import customer_zones, quiet_until
from app.providers.base import PaymentProvider, SubscriptionStatus
from app.services.enrichment import MANDATE_INELIGIBLE_STATUSES, is_captured
from app.services.fraud import FraudAssessment

_CONTACT_ACTIONS = {ActionType.SEND_EMAIL_RECOVERY, ActionType.GENERATE_VOICE_MESSAGE, ActionType.CREATE_PAYMENT_LINK}
_QUIET_HOUR_GATED_ACTIONS = {ActionType.SEND_EMAIL_RECOVERY, ActionType.GENERATE_VOICE_MESSAGE}


@dataclass(frozen=True)
class ContactHistory:
    """Messages to one customer in the last 24 hours, for any of their cases."""

    count: int = 0
    oldest: datetime | None = None
    latest: datetime | None = None


@dataclass
class SafetyGateResult:
    allowed: bool
    block_reason: BlockReason | None = None
    requires_human_approval: bool = False
    retry_after: datetime | None = None
    checks: dict = field(default_factory=dict)


def _as_aware_utc(value: datetime) -> datetime:
    """SQLite drops tzinfo on round-trip even for DateTime(timezone=True)
    columns; Postgres does not. Normalize so age math works on both.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def evaluate(
    case: RecoveryCase,
    action: ActionType,
    *,
    provider: PaymentProvider,
    settings: Settings,
    already_approved: bool = False,
    in_progress: bool = False,
    contacts: ContactHistory | None = None,
    fraud: FraudAssessment | None = None,
    now: datetime | None = None,
) -> SafetyGateResult:
    """`in_progress` is for a step of an action this gate has already allowed,
    such as the email that carries the link. What may have changed since is
    checked again; the decision itself (score, amount, attempts) is not."""
    now = now or datetime.now(timezone.utc)
    checks: dict = {}

    allowed_statuses = IN_PROGRESS_STATUSES if in_progress else ACTIONABLE_STATUSES
    if case.status not in {s.value for s in allowed_statuses}:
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

    if fraud and fraud.level == RiskLevel.HIGH:
        # Not something a person can approve: helping would help the attacker.
        return SafetyGateResult(allowed=False, block_reason=BlockReason.FRAUD_RISK_HIGH, checks=checks)
    if fraud:
        checks["fraud_risk"] = fraud.level.value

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
        if contacts and contacts.count >= settings.max_contacts_per_customer_24h:
            retry_after = _as_aware_utc(contacts.oldest) + timedelta(hours=24)
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.CUSTOMER_CONTACT_LIMIT, retry_after=retry_after, checks=checks
            )
        if contacts and contacts.latest:
            retry_after = _as_aware_utc(contacts.latest) + timedelta(minutes=settings.contact_cooldown_minutes)
            if retry_after > now:
                return SafetyGateResult(
                    allowed=False, block_reason=BlockReason.CONTACT_COOLDOWN, retry_after=retry_after, checks=checks
                )

        zones = customer_zones(case.customer_phone, case.currency, settings.default_timezone)
        retry_after = quiet_until(now, zones, settings.quiet_hours_start, settings.quiet_hours_end)
        checks["quiet_hours"] = retry_after is not None
        if retry_after:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.QUIET_HOURS, retry_after=retry_after, checks=checks
            )

    if action == ActionType.CREATE_PAYMENT_LINK:
        if case.active_payment_link_id and not in_progress:
            return SafetyGateResult(allowed=False, block_reason=BlockReason.ACTIVE_LINK_EXISTS, checks=checks)
        checks["active_link_exists"] = False

        if payment and case.amount > payment.amount:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.AMOUNT_EXCEEDS_OUTSTANDING, checks=checks
            )
        checks["amount_within_outstanding"] = True

        if pipeline == PipelineType.MANDATE_FAILURE and not provider.can_settle_subscription:
            # A link now could be paid on the same day the provider's own retry works.
            subscription = provider.fetch_subscription(case.subscription_id) if case.subscription_id else None
            if subscription and subscription.status == SubscriptionStatus.PAST_DUE:
                return SafetyGateResult(
                    allowed=False,
                    block_reason=BlockReason.PROVIDER_STILL_RETRYING,
                    retry_after=now + timedelta(hours=24),
                    checks=checks,
                )
            checks["provider_stopped_retrying"] = True

    if action == ActionType.RETRY_MANDATE:
        subscription = provider.fetch_subscription(case.subscription_id) if case.subscription_id else None
        # Unknown to the provider means its state cannot be confirmed.
        if not subscription or subscription.last_charge_paid or subscription.status in MANDATE_INELIGIBLE_STATUSES:
            return SafetyGateResult(
                allowed=False, block_reason=BlockReason.SUBSCRIPTION_INELIGIBLE, checks=checks
            )
        checks["subscription_eligible_for_retry"] = True

    if in_progress:
        return SafetyGateResult(allowed=True, checks=checks)

    if case.attempt_count >= settings.max_case_attempts:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.MAX_ATTEMPTS_EXCEEDED, checks=checks)
    checks["attempt_count"] = case.attempt_count

    case_age_hours = (now - _as_aware_utc(case.clock_from or case.created_at)).total_seconds() / 3600.0
    if case_age_hours > settings.case_max_age_hours:
        return SafetyGateResult(allowed=False, block_reason=BlockReason.CASE_EXPIRED, checks=checks)
    checks["case_age_hours"] = round(case_age_hours, 2)

    lowest_score = settings.lowest_score_to_act(case.model_version)
    if case.recoverability_score is not None and case.recoverability_score < lowest_score:
        return SafetyGateResult(
            allowed=False, block_reason=BlockReason.CONFIDENCE_BELOW_THRESHOLD, checks=checks
        )
    checks["recoverability_score"] = case.recoverability_score

    # Sending the case to a person is what a review would do anyway.
    if fraud and fraud.level == RiskLevel.MEDIUM and not already_approved and action != ActionType.ROUTE_TO_SUPPORT:
        return SafetyGateResult(
            allowed=False,
            block_reason=BlockReason.FRAUD_REVIEW_REQUIRED,
            requires_human_approval=True,
            checks=checks,
        )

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
