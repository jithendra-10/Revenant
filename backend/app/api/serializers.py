"""ORM -> JSON dict serializers for API responses.

Responses use whole currency units (rupees, dollars); the database uses the
smallest unit. `*_inr` is the value in rupees at the fixed reference rate, or
null if the currency has no rate. A value that is not known is returned as null -- never replaced with a plausible one.
"""
from datetime import datetime, timezone

from app.config import Settings, get_settings
from app.db.models import (
    ActionRecord,
    AuditLog,
    DecisionReceipt,
    LedgerTransaction,
    ReconciliationRun,
    RecoveryCase,
    RecoveryLedger,
)
from app.domain.enums import AuditEventType, BlockReason
from app.domain.money import format_money, to_inr_paise, to_major
from app.services.books import Totals


def _mask_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    masked_local = local[0] + "***" if local else "***"
    return f"{masked_local}@{domain}"


def _mask_phone(phone: str | None) -> str | None:
    if not phone or len(phone) < 4:
        return None
    return "*" * (len(phone) - 4) + phone[-4:]


def confidence_label(score: float | None, settings: Settings, model_version: str | None = None) -> str:
    """Bucket the raw recoverability score into HIGH/MEDIUM/LOW for the UI."""
    if score is None:
        return "UNKNOWN"
    if score >= settings.confidence_auto_threshold:
        return "HIGH"
    if score >= settings.lowest_score_to_act(model_version):
        return "MEDIUM"
    return "LOW"


def iso(value: datetime) -> str:
    """SQLite drops the timezone; every stored time is UTC, so say so."""
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def paise_to_inr(paise: float | None) -> float | None:
    return to_major(paise, "INR")


def _to_inr(amount: float | None, currency: str) -> float | None:
    return None if amount is None else paise_to_inr(to_inr_paise(amount, currency))


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------

def case_to_dict(case: RecoveryCase, *, receipt_id: str | None = None, settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    return {
        "id": case.id,
        "pipeline": case.pipeline,
        "status": case.status,
        "provider": case.provider,
        "amount": to_major(case.amount, case.currency),
        "currency": case.currency,
        "amount_inr": _to_inr(case.amount, case.currency),
        "customer": {
            "masked_email": _mask_email(case.customer_email),
            "masked_phone": _mask_phone(case.customer_phone),
            "opted_out": case.opt_out,
            "disputed": case.dispute_flag,
        },
        "payment_method": case.payment_method,
        "reference_ids": {
            "payment_id": case.payment_id,
            "order_id": case.order_id,
            "subscription_id": case.subscription_id,
        },
        "recoverability": case.recoverability_score,
        "confidence": confidence_label(case.recoverability_score, settings, case.model_version),
        "failure_category": case.failure_category,
        "failure_reason": case.failure_reason,
        "recommended_action": case.recommended_action,
        "expected_net_value": to_major(case.expected_net_value, case.currency),
        "expected_net_value_inr": _to_inr(case.expected_net_value, case.currency),
        "approval_required": case.approval_required,
        "fraud_level": case.fraud_level,
        "fraud_reasons": case.fraud_reasons or [],
        "active_payment_link_id": case.active_payment_link_id,
        "contact_count": case.contact_count,
        "max_contacts": settings.max_contacts_per_case,
        "attempt_count": case.attempt_count,
        "model_version": case.model_version,
        "decision_id": receipt_id,
        "demo_data": case.demo_data,
        "created_at": iso(case.created_at),
        "updated_at": iso(case.updated_at),
    }


def case_detail_to_dict(
    case: RecoveryCase,
    *,
    events: list[AuditLog],
    actions: list[ActionRecord],
    receipt: DecisionReceipt | None,
) -> dict:
    """A single case with everything the inspection view shows."""
    return {
        **case_to_dict(case, receipt_id=receipt.id if receipt else None),
        "history": [audit_to_dict(e) for e in events],
        "actions": [action_to_dict(a) for a in actions],
        "receipt": receipt_to_dict(receipt, case.currency) if receipt else None,
    }


def action_to_dict(action: ActionRecord) -> dict:
    result = action.result or {}
    payload = action.payload or {}
    return {
        "id": action.id,
        "action_type": action.action_type,
        "status": action.status,
        "external_ref": action.external_ref,
        "subject": payload.get("subject"),
        "script": payload.get("script"),
        "link_url": result.get("url") or result.get("short_url"),  # rows from before 0003 use the second
        "note": action.last_error or result.get("reason") or result.get("error"),
        "created_at": iso(action.created_at),
    }


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

_AUDIT_RESULTS = {
    AuditEventType.SAFETY_GATE_BLOCKED.value: "BLOCKED",
    AuditEventType.SIGNATURE_REJECTED.value: "BLOCKED",
    AuditEventType.ILLEGAL_TRANSITION.value: "BLOCKED",
    AuditEventType.DUPLICATE_SUPPRESSED.value: "SUPPRESSED",
    AuditEventType.CASE_SUPPRESSED.value: "SUPPRESSED",
    AuditEventType.APPROVAL_REQUESTED.value: "FLAGGED",
    AuditEventType.EMAIL_FAILED.value: "FAILED",
    AuditEventType.ACTION_FAILED.value: "FAILED",
    AuditEventType.EVENT_FAILED.value: "FAILED",
    AuditEventType.MESSAGE_DELAYED.value: "DELAYED",
    AuditEventType.EXTRA_PAYMENT.value: "FLAGGED",
    AuditEventType.RECOVERY_PAUSED.value: "FLAGGED",
    AuditEventType.FRAUD_RISK_FOUND.value: "FLAGGED",
    AuditEventType.RECEIPT_GENERATION_FAILED.value: "FAILED",
    AuditEventType.SIGN_IN_FAILED.value: "FAILED",
    AuditEventType.ACCESS_DENIED.value: "BLOCKED",
}


def _money_text(meta: dict) -> str:
    if meta.get("amount") is None:
        return ""
    return f" of {format_money(meta['amount'], meta.get('currency') or 'INR')}"


def _audit_details(entry: AuditLog) -> str:
    meta = entry.event_metadata or {}
    event = entry.event_type
    if event == AuditEventType.DISPUTE_UPDATED.value:
        return f"Dispute {meta.get('dispute_id')}{_money_text(meta)}: {entry.after_state}"
    if event in {AuditEventType.PAYMENT_REFUNDED.value, AuditEventType.REFUND_FAILED.value}:
        what = "failed" if event == AuditEventType.REFUND_FAILED.value else "paid back"
        return f"Refund {meta.get('refund_id')}{_money_text(meta)} {what}"
    if event == AuditEventType.EXTRA_PAYMENT.value:
        return f"Payment {meta.get('payment_id')} came in on top of the first one and has to be given back"
    if event == AuditEventType.LINK_CLOSED.value:
        return f"Payment link {meta.get('link_id')}: {meta.get('state')}"
    if event == AuditEventType.MESSAGE_DELAYED.value:
        return f"{meta.get('action')} waits until {meta.get('until')} ({meta.get('block_reason')})"
    if event == AuditEventType.FRAUD_RISK_FOUND.value:
        reasons = "; ".join(s["detail"] for s in meta.get("signals", []))
        return f"Fraud risk {str(meta.get('level')).lower()}: {reasons}"
    if event == AuditEventType.EVENT_FAILED.value:
        return f"Event {meta.get('event_id')} could not be processed: {meta.get('reason')}"
    if event == AuditEventType.MANUAL_REQUEST.value:
        return f"Asked for: {meta.get('request')}"
    if event == AuditEventType.ACCESS_DENIED.value:
        return f"{meta.get('request')} is not allowed for the role {meta.get('role')}"
    if event == AuditEventType.USER_CREATED.value:
        return f"Account {meta.get('username')} with the role {meta.get('role')}"
    if event == AuditEventType.USER_CHANGED.value:
        changes = ", ".join(f"{k} {v}" for k, v in meta.items() if k != "username")
        return f"Account {meta.get('username')}: {changes}"
    if entry.before_state and entry.after_state:
        text = f"{entry.before_state} -> {entry.after_state}"
        return f"{text} ({meta['reason']})" if meta.get("reason") else text
    if event == AuditEventType.WEBHOOK_RECEIVED.value:
        source = f" from {meta['provider']}" if meta.get("provider") else ""
        return f"{meta.get('event_type')} received{source} (event {meta.get('event_id')})"
    if event == AuditEventType.SIGNATURE_VERIFIED.value:
        return f"Event {meta.get('event_id')} accepted as authentic"
    if event == AuditEventType.DUPLICATE_SUPPRESSED.value:
        return f"Event {meta.get('event_id')} was already processed, so it was ignored"
    if event == AuditEventType.SAFETY_GATE_BLOCKED.value:
        prefix = f"{meta['action']} blocked" if meta.get("action") else "Action blocked"
        return f"{prefix}: {meta.get('block_reason')}"
    if event == AuditEventType.MODEL_SCORED.value:
        return f"Recovery score {meta.get('score')} ({meta.get('model_version')})"
    if event == AuditEventType.ROOT_CAUSE_CLASSIFIED.value:
        return f"Cause: {meta.get('category')}"
    if event in {AuditEventType.ACTION_PROPOSED.value, AuditEventType.ACTION_EXECUTED.value}:
        return f"Action: {meta.get('action')}"
    if event == AuditEventType.PAYMENT_CAPTURED.value:
        return f"Payment {meta.get('payment_id') or 'for ' + str(meta.get('subscription_id'))} confirmed"
    if meta.get("reason"):
        return str(meta["reason"])
    return event.replace("_", " ").capitalize()


def audit_to_dict(entry: AuditLog) -> dict:
    return {
        "id": entry.id,
        "seq": entry.seq,
        "timestamp": iso(entry.timestamp),
        "event_type": entry.event_type,
        "actor": entry.actor,
        "case_id": entry.case_id,
        "correlation_id": entry.correlation_id,
        "before_state": entry.before_state,
        "after_state": entry.after_state,
        "result": entry.result or _AUDIT_RESULTS.get(entry.event_type, "SUCCESS"),
        "details": _audit_details(entry),
        "metadata": entry.event_metadata or {},
    }


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

def transaction_to_dict(transaction: LedgerTransaction) -> dict:
    currency = transaction.currency
    return {
        "id": transaction.id,
        "kind": transaction.kind,
        "case_id": transaction.case_id,
        "provider": transaction.provider,
        "reference": transaction.reference,
        "currency": currency,
        "created_at": iso(transaction.created_at),
        "lines": [{"account": x.account, "amount": to_major(x.amount, currency)} for x in transaction.lines],
    }


def reconciliation_to_dict(run: ReconciliationRun) -> dict:
    issues = []
    for issue in run.issues:
        currency = issue.get("currency")
        amounts = {
            k: to_major(issue[k], currency) if currency and issue.get(k) is not None else None for k in ("ours", "theirs")
        }
        issues.append({"provider": None, "case_id": None, "payment_id": None, "currency": None, **issue, **amounts})
    return {
        "id": run.id,
        "started_at": iso(run.started_at),
        "checked": run.checked,
        "not_checked": run.not_checked,
        "issues": issues,
    }


def _money_state(totals: Totals) -> str:
    if totals.held:
        return "DISPUTED"
    if totals.lost:
        return "CHARGED_BACK"
    if totals.refunded:
        return "PARTLY_REFUNDED" if totals.net else "REFUNDED"
    return "KEPT"


def ledger_to_dict(entry: RecoveryLedger, totals: Totals | None) -> dict:
    orig, rec = entry.original_amount, entry.recovered_amount
    totals = totals or Totals(entry.currency)
    simulated = entry.simulated or entry.demo_data
    return {
        "id": entry.id,
        "case_id": entry.case_id,
        "provider": entry.provider,
        "pipeline": entry.pipeline,
        "payment_ref": entry.payment_id,
        "currency": entry.currency,
        "original_amount": to_major(orig, entry.currency),
        "recovered_amount": to_major(rec, entry.currency),
        "original_amount_inr": _to_inr(orig, entry.currency),
        "recovered_amount_inr": _to_inr(rec, entry.currency),
        "refunded_amount": to_major(totals.refunded, entry.currency),
        "disputed_amount": to_major(totals.held + totals.lost, entry.currency),
        "net_amount": to_major(totals.net, entry.currency),
        "net_amount_inr": _to_inr(totals.net, entry.currency),
        "recovery_percentage": round(rec / orig * 100, 1) if orig else None,
        "recovery_timestamp": iso(entry.verified_at),
        "action_taken": entry.action,
        "verification_source": "Simulated payment event" if simulated else entry.verified_by,
        "money_state": _money_state(totals),
        # Demo payments are never presented as verified money.
        "status": "SIMULATED" if simulated else "VERIFIED",
    }


# ---------------------------------------------------------------------------
# Decision receipts
# ---------------------------------------------------------------------------

_PASSED_CHECKS = {
    "case_actionable": "Case is open for action",
    "pipeline_action_compatible": "Action is allowed for this pipeline",
    "payment_already_captured": "Payment is still unpaid",
    "dispute_flag": "No dispute on the payment",
    "fraud_risk": "Fraud risk is not high",
    "opt_out": "Customer has not opted out",
    "contact_count": "Contact limit not reached",
    "quiet_hours": "Outside quiet hours",
    "active_link_exists": "No other active payment link",
    "amount_within_outstanding": "Amount is not more than what is owed",
    "subscription_eligible_for_retry": "Subscription can be retried",
    "provider_stopped_retrying": "Provider no longer charges by itself",
    "attempt_count": "Attempt limit not reached",
    "case_age_hours": "Case is recent enough",
    "recoverability_score": "Recovery score is high enough",
    "approval_threshold_ok": "Amount is within the automatic limit",
}

_APPROVAL_REASONS = {BlockReason.APPROVAL_REQUIRED.value, BlockReason.FRAUD_REVIEW_REQUIRED.value}

_VALUE_CHECKS = {
    "contact_count": "{} contacts so far",
    "fraud_risk": "Level {}",
    "attempt_count": "{} attempts so far",
    "case_age_hours": "{} hours old",
    "recoverability_score": "Score {}",
}


def policy_checks_to_list(checks: dict | None) -> list[dict]:
    """The safety gate stops at the first failure, so this is the checks that
    passed, in order, followed by the one that stopped the action (if any)."""
    checks = dict(checks or {})
    block_reason = checks.pop("block_reason", None)
    fraud_signals = checks.pop("fraud_signals", [])
    items = []
    for key, value in checks.items():
        if key in {"payment_already_captured", "quiet_hours"} and value:
            continue  # recorded as true only when it is the reason for the block
        detail = _VALUE_CHECKS[key].format(value) if key in _VALUE_CHECKS and value is not None else None
        items.append({"id": key, "name": _PASSED_CHECKS.get(key, key), "status": "PASSED", "reason": detail})
    if block_reason:
        needs_approval = block_reason in _APPROVAL_REASONS
        about_fraud = block_reason in {BlockReason.FRAUD_RISK_HIGH.value, BlockReason.FRAUD_REVIEW_REQUIRED.value}
        items.append(
            {
                "id": block_reason,
                "name": "Needs human approval" if needs_approval else "Blocked",
                "status": "WARNING" if needs_approval else "BLOCKED",
                "reason": "; ".join(fraud_signals) if about_fraud and fraud_signals else block_reason,
            }
        )
    return items


def _alternatives_to_list(alternatives: list | None, currency: str) -> list[dict]:
    items = []
    for alt in alternatives or []:
        if isinstance(alt, str):  # rows written before values were stored
            alt = {"action": alt}
        items.append(
            {
                "action": alt["action"],
                "expected_net_value": to_major(alt.get("expected_net_value"), currency),
                "recovery_probability": alt.get("recovery_probability"),
            }
        )
    return items


def receipt_to_dict(receipt: DecisionReceipt, currency: str) -> dict:
    return {
        "receipt_id": receipt.id,
        "case_id": receipt.case_id,
        "generated_at": iso(receipt.generated_at),
        "status": receipt.status,
        "failure_reason": receipt.failure_reason,
        "llm_model": receipt.llm_model,
        "prompt_version": receipt.prompt_version,
        "policy_version": receipt.policy_version,
        "model_version": receipt.model_version,
        "evidence_snapshot": receipt.evidence_snapshot,
        "recoverability_score": receipt.recoverability_score,
        "failure_category": receipt.failure_category,
        "proposed_action": receipt.proposed_action,
        "alternatives_considered": _alternatives_to_list(receipt.alternatives_considered, currency),
        "policy_checks": policy_checks_to_list(receipt.policy_checks),
        "approval_required": receipt.approval_required,
        "narrative": receipt.narrative,
        "email_draft": (
            {"subject": receipt.email_draft_subject, "body": receipt.email_draft_body}
            if receipt.email_draft_body
            else None
        ),
        "voice_script_hinglish": receipt.voice_script_hinglish,
    }
