"""Deterministic root-cause classifiers for Pipeline A and Pipeline C
(spec 12.2).

Rule-based rather than ML-based: the mapping from provider failure codes to
root cause is well understood domain knowledge, so a transparent rule table
is both more auditable and more accurate than a trained classifier here.
Unmatched evidence always falls back to UNKNOWN with low confidence rather
than guessing (spec principle: "the system must be able to abstain").

The Stripe and PayPal adapters translate their codes into words these rules
know. Razorpay's own reasons are used as they are.
"""
from dataclasses import dataclass

from app.domain.enums import RootCauseA, RootCauseC

# Ordered rule list; first match wins. Order matters (e.g. "invalid" must not
# shadow "insufficient").
_RULES: list[tuple[str, RootCauseA]] = [
    ("duplicate", RootCauseA.DUPLICATE_ATTEMPT),
    ("insufficient", RootCauseA.INSUFFICIENT_FUNDS),
    ("balance", RootCauseA.INSUFFICIENT_FUNDS),
    ("funds", RootCauseA.INSUFFICIENT_FUNDS),
    ("otp", RootCauseA.CUSTOMER_AUTH_FAILURE),
    ("3ds", RootCauseA.CUSTOMER_AUTH_FAILURE),
    ("authentication", RootCauseA.CUSTOMER_AUTH_FAILURE),
    ("auth_failed", RootCauseA.CUSTOMER_AUTH_FAILURE),
    ("expired", RootCauseA.INVALID_INSTRUMENT),
    ("invalid_card", RootCauseA.INVALID_INSTRUMENT),
    ("blocked", RootCauseA.INVALID_INSTRUMENT),
    ("invalid", RootCauseA.INVALID_INSTRUMENT),
    ("restricted", RootCauseA.POLICY_INELIGIBLE),
    ("not_allowed", RootCauseA.POLICY_INELIGIBLE),
    ("policy", RootCauseA.POLICY_INELIGIBLE),
    ("gateway", RootCauseA.TRANSIENT_GATEWAY),
    ("timeout", RootCauseA.TRANSIENT_GATEWAY),
    ("network", RootCauseA.TRANSIENT_GATEWAY),
]


@dataclass
class RootCauseResult:
    category: RootCauseA
    confidence: float
    matched_signal: str | None


def classify(*, failure_code: str | None, failure_reason: str | None, failure_step: str | None) -> RootCauseResult:
    haystack = " ".join(filter(None, [failure_code, failure_reason, failure_step])).lower()

    if not haystack.strip():
        return RootCauseResult(category=RootCauseA.UNKNOWN, confidence=0.0, matched_signal=None)

    for needle, category in _RULES:
        if needle in haystack:
            return RootCauseResult(category=category, confidence=0.9, matched_signal=needle)

    return RootCauseResult(category=RootCauseA.UNKNOWN, confidence=0.2, matched_signal=None)


# Pipeline C: subscription/administrative status always wins over the
# failure-text rules below -- a paused/cancelled subscription is an
# administrative matter regardless of why the last charge failed.
# A halted one is not: the provider only gave up on charging it.
_MANDATE_INELIGIBLE_STATUSES = {"paused", "cancelled", "expired"}

_MANDATE_RULES: list[tuple[str, RootCauseC]] = [
    ("expired", RootCauseC.EXPIRED_CARD_MANDATE),
    ("invalid_card", RootCauseC.EXPIRED_CARD_MANDATE),
    ("limit", RootCauseC.LIMIT_EXCEEDED),
    ("exceeded", RootCauseC.LIMIT_EXCEEDED),
    ("insufficient", RootCauseC.TRANSIENT_BANK_FAILURE),
    ("balance", RootCauseC.TRANSIENT_BANK_FAILURE),
    ("auth", RootCauseC.TRANSIENT_BANK_FAILURE),
    ("bank", RootCauseC.TRANSIENT_BANK_FAILURE),
    ("timeout", RootCauseC.TRANSIENT_BANK_FAILURE),
    ("network", RootCauseC.TRANSIENT_BANK_FAILURE),
]


@dataclass
class MandateRootCauseResult:
    category: RootCauseC
    confidence: float
    matched_signal: str | None


def classify_mandate_failure(
    *, failure_reason: str | None, subscription_status: str | None
) -> MandateRootCauseResult:
    if subscription_status in _MANDATE_INELIGIBLE_STATUSES:
        return MandateRootCauseResult(
            category=RootCauseC.SUBSCRIPTION_PAUSED, confidence=0.95, matched_signal=subscription_status
        )

    haystack = (failure_reason or "").lower()
    if not haystack.strip():
        return MandateRootCauseResult(category=RootCauseC.UNKNOWN, confidence=0.0, matched_signal=None)

    for needle, category in _MANDATE_RULES:
        if needle in haystack:
            return MandateRootCauseResult(category=category, confidence=0.9, matched_signal=needle)

    return MandateRootCauseResult(category=RootCauseC.UNKNOWN, confidence=0.2, matched_signal=None)
