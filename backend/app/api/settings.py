"""Merchant policy settings (spec section 13; frontend spec Screen 10).

Read-only in P0: values are sourced from process-wide environment config,
not yet a per-merchant DB override. The Safety Gate already reads from this
same `Settings` object, so this endpoint is guaranteed to reflect what is
actually enforced -- never a value the frontend could drift from.
"""
from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.providers.registry import available_providers

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("")
def get_policy_settings(settings: Settings = Depends(get_settings)):
    return {
        "data": {
            "approval_threshold_inr": settings.approval_threshold_inr,
            "max_contacts_per_case": settings.max_contacts_per_case,
            "max_contacts_per_customer_24h": settings.max_contacts_per_customer_24h,
            "contact_cooldown_minutes": settings.contact_cooldown_minutes,
            "default_timezone": settings.default_timezone,
            "quiet_hours_start": settings.quiet_hours_start,
            "quiet_hours_end": settings.quiet_hours_end,
            "default_link_expiry_hours": settings.default_link_expiry_hours,
            "confidence_abstain_threshold": settings.confidence_abstain_threshold,
            "trained_abstain_threshold": settings.trained_abstain_threshold,
            "confidence_auto_threshold": settings.confidence_auto_threshold,
            "max_case_attempts": settings.max_case_attempts,
            "case_max_age_hours": settings.case_max_age_hours,
            "demo_mode": settings.demo_mode,
            "providers": available_providers(settings),
            "inr_rates": settings.inr_rates,
        },
        "meta": {
            "editable": False,
            "note": "Read-only in P0. PUT /settings needs per-merchant policy storage, planned for P1.",
        },
    }
