"""Feature engineering for the Pipeline A recoverability model (spec 12.1)."""
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.domain.money import to_inr_paise


def amount_band(amount: int, currency: str) -> str:
    paise = to_inr_paise(amount, currency)
    if paise is None:
        return "high"  # size unknown, so be careful
    rupees = paise / 100
    if rupees < 1000:
        return "low"
    if rupees <= 10000:
        return "medium"
    return "high"


@dataclass
class PipelineAFeatures:
    failure_code: str | None
    failure_source: str | None
    payment_method: str | None
    amount_band: str
    num_prior_attempts: int
    customer_prior_success_count: int
    time_since_failure_minutes: float
    hour_of_day: int
    day_of_week: int
    root_cause: str | None = None
    missing_features: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "root_cause": self.root_cause,
            "failure_code": self.failure_code,
            "failure_source": self.failure_source,
            "payment_method": self.payment_method,
            "amount_band": self.amount_band,
            "num_prior_attempts": self.num_prior_attempts,
            "customer_prior_success_count": self.customer_prior_success_count,
            "time_since_failure_minutes": self.time_since_failure_minutes,
            "hour_of_day": self.hour_of_day,
            "day_of_week": self.day_of_week,
            "missing_features": self.missing_features,
        }


def build_pipeline_a_features(
    *,
    failure_code: str | None,
    failure_source: str | None,
    payment_method: str | None,
    amount: int,
    currency: str = "INR",
    num_prior_attempts: int,
    customer_prior_success_count: int,
    failed_at: datetime | None,
    root_cause: str | None = None,
    now: datetime | None = None,
) -> PipelineAFeatures:
    missing: list[str] = []
    if failure_code is None:
        missing.append("failure_code")
    if payment_method is None:
        missing.append("payment_method")

    now = now or datetime.now(timezone.utc)
    if failed_at is None:
        failed_at = now
        missing.append("failed_at")
    elif failed_at.tzinfo is None:
        # SQLite drops tzinfo on round-trip even for tz-aware columns.
        failed_at = failed_at.replace(tzinfo=timezone.utc)

    minutes_elapsed = max((now - failed_at).total_seconds() / 60.0, 0.0)

    return PipelineAFeatures(
        failure_code=failure_code,
        failure_source=failure_source,
        payment_method=payment_method,
        amount_band=amount_band(amount, currency),
        num_prior_attempts=num_prior_attempts,
        customer_prior_success_count=customer_prior_success_count,
        time_since_failure_minutes=minutes_elapsed,
        hour_of_day=now.hour,
        day_of_week=now.weekday(),
        root_cause=root_cause,
        missing_features=missing,
    )


@dataclass
class PipelineBFeatures:
    """Pipeline B (checkout abandonment) feature contract (spec 12.1)."""

    time_since_order_minutes: float
    amount_band: str
    customer_prior_orders: int
    merchant_category: str
    order_hour: int
    has_customer_email: bool
    device_type: str
    missing_features: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "time_since_order_minutes": self.time_since_order_minutes,
            "amount_band": self.amount_band,
            "customer_prior_orders": self.customer_prior_orders,
            "merchant_category": self.merchant_category,
            "order_hour": self.order_hour,
            "has_customer_email": self.has_customer_email,
            "device_type": self.device_type,
            "missing_features": self.missing_features,
        }


def build_pipeline_b_features(
    *,
    order_created_at: datetime | None,
    amount: int,
    currency: str = "INR",
    customer_prior_orders: int = 0,
    merchant_category: str = "general",
    has_customer_email: bool,
    device_type: str = "unknown",
    now: datetime | None = None,
) -> PipelineBFeatures:
    missing: list[str] = []
    now = now or datetime.now(timezone.utc)

    if order_created_at is None:
        order_created_at = now
        missing.append("order_created_at")
    elif order_created_at.tzinfo is None:
        # SQLite drops tzinfo on round-trip even for tz-aware columns.
        order_created_at = order_created_at.replace(tzinfo=timezone.utc)

    minutes_elapsed = max((now - order_created_at).total_seconds() / 60.0, 0.0)

    return PipelineBFeatures(
        time_since_order_minutes=minutes_elapsed,
        amount_band=amount_band(amount, currency),
        customer_prior_orders=customer_prior_orders,
        merchant_category=merchant_category,
        order_hour=now.hour,
        has_customer_email=has_customer_email,
        device_type=device_type,
        missing_features=missing,
    )


@dataclass
class PipelineCFeatures:
    """Pipeline C (mandate/subscription failure) feature contract (spec 12.1)."""

    failure_reason: str | None
    payment_method: str | None
    subscription_age_days: int
    prior_successful_charges: int
    days_since_last_success: int
    amount_band: str
    missing_features: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "failure_reason": self.failure_reason,
            "payment_method": self.payment_method,
            "subscription_age_days": self.subscription_age_days,
            "prior_successful_charges": self.prior_successful_charges,
            "days_since_last_success": self.days_since_last_success,
            "amount_band": self.amount_band,
            "missing_features": self.missing_features,
        }


def build_pipeline_c_features(
    *,
    failure_reason: str | None,
    payment_method: str | None,
    subscription_age_days: int = 0,
    prior_successful_charges: int = 0,
    days_since_last_success: int = 0,
    amount: int,
    currency: str = "INR",
) -> PipelineCFeatures:
    missing: list[str] = []
    if failure_reason is None:
        missing.append("failure_reason")
    if payment_method is None:
        missing.append("payment_method")

    return PipelineCFeatures(
        failure_reason=failure_reason,
        payment_method=payment_method,
        subscription_age_days=subscription_age_days,
        prior_successful_charges=prior_successful_charges,
        days_since_last_success=days_since_last_success,
        amount_band=amount_band(amount, currency),
        missing_features=missing,
    )
