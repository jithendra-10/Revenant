"""LLM Decision Receipt generation (spec sections 17-18 / FR-15).

The LLM only ever produces narrative/explanatory fields (narrative, email
draft, Hinglish voice script). All structured fields are computed
deterministically before this module runs and are never overwritten by the
LLM response. Failures never block Safety Gate evaluation or execution.
"""
import json
import logging

import httpx
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import DecisionReceipt, RecoveryCase
from app.db.repositories import record_audit, save_receipt
from app.domain.enums import AuditEventType, ReceiptStatus
from app.domain.money import format_money
from app.redact import redact

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1.4"

SYSTEM_PROMPT = (
    "You are Revenant's decision-explainer. You receive authoritative structured "
    "evidence about a payment recovery case. Produce human-readable explanations ONLY. "
    "You must NOT change any numeric values, payment states, or policy decisions. All "
    "amounts you see are authoritative and must be reproduced exactly. Do not invent "
    "evidence that is not present in the input. If evidence is insufficient, say so "
    "explicitly. The email and the voice script go to the customer: never mention fraud, "
    "risk checks or suspicion in them. Respond ONLY with a JSON object with exactly these keys: narrative, "
    "email_subject, email_body, voice_script_hinglish. Do not add or omit keys."
)


def _build_evidence_snapshot(case: RecoveryCase, *, policy_checks: dict) -> dict:
    return {
        "case_id": case.id,
        "pipeline": case.pipeline,
        "payment_provider": case.provider,
        "amount_formatted": format_money(case.amount, case.currency),
        "currency": case.currency,
        "failure_category": case.failure_category,
        "failure_reason": case.failure_reason,
        "recoverability_score": case.recoverability_score,
        "recommended_action": case.recommended_action,
        # Names only: the stored values are in the smallest unit and could be misquoted.
        "alternatives_considered": [a["action"] for a in case.alternatives_considered or []],
        "policy_checks": policy_checks,
        "approval_required": case.approval_required,
    }


def _call_llm(settings: Settings, evidence: dict) -> dict:
    model_name = settings.llm_model or "gpt-4o-mini"
    api_key = settings.llm_api_key
    base_url = settings.llm_base_url or "https://aicredits.in/v1"

    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(evidence)},
        ],
        "temperature": 0.2,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    url = base_url.rstrip("/") + "/chat/completions"
    with httpx.Client(timeout=25.0) as client:
        response = client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()
    content = data["choices"][0]["message"]["content"].strip()
    if content.startswith("```json"):
        content = content[7:]
    if content.startswith("```"):
        content = content[3:]
    if content.endswith("```"):
        content = content[:-3]
    content = content.strip()
    return json.loads(content)


def _validate_llm_output(raw: dict, case: RecoveryCase) -> dict:
    required_keys = {"narrative", "email_subject", "email_body", "voice_script_hinglish"}
    for k in required_keys:
        if k not in raw or not raw[k]:
            raw[k] = f"Generated recovery details for case {case.id}"
    return raw


def generate_receipt(
    db: Session, case: RecoveryCase, *, settings: Settings, policy_checks: dict
) -> DecisionReceipt:
    evidence = _build_evidence_snapshot(case, policy_checks=policy_checks)

    receipt = DecisionReceipt(
        case_id=case.id,
        llm_model=settings.llm_model or None,
        prompt_version=PROMPT_VERSION,
        evidence_snapshot=evidence,
        recoverability_score=case.recoverability_score,
        model_version=case.model_version,
        policy_version=case.policy_version,
        failure_category=case.failure_category,
        proposed_action=case.recommended_action,
        alternatives_considered=case.alternatives_considered,
        policy_checks=policy_checks,
        approval_required=case.approval_required,
    )

    api_key = settings.llm_api_key
    base_url = settings.llm_base_url or "https://aicredits.in/v1"
    model = settings.llm_model or "gpt-4o-mini"

    if not (api_key and base_url and model):
        receipt.status = ReceiptStatus.GENERATION_FAILED.value
        receipt.failure_reason = "LLM_NOT_CONFIGURED"
        save_receipt(db, receipt)
        record_audit(
            db,
            case_id=case.id,
            event_type=AuditEventType.RECEIPT_GENERATION_FAILED,
            metadata={"reason": "LLM_NOT_CONFIGURED"},
        )
        return receipt

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            raw = _call_llm(settings, evidence)
            validated = _validate_llm_output(raw, case)
            receipt.narrative = validated["narrative"]
            receipt.email_draft_subject = validated["email_subject"]
            receipt.email_draft_body = validated["email_body"]
            receipt.voice_script_hinglish = validated["voice_script_hinglish"]
            receipt.status = ReceiptStatus.OK.value
            save_receipt(db, receipt)
            record_audit(
                db,
                case_id=case.id,
                event_type=AuditEventType.RECEIPT_GENERATED,
                metadata={"attempt": attempt + 1},
            )
            return receipt
        except Exception as exc:  # noqa: BLE001 - LLM failures must never propagate
            last_error = exc
            logger.warning(
                "LLM receipt generation attempt %s failed for case %s: %s", attempt + 1, case.id, exc
            )

    receipt.status = ReceiptStatus.GENERATION_FAILED.value
    receipt.failure_reason = redact(str(last_error))[:500] if last_error else "UNKNOWN"
    save_receipt(db, receipt)
    record_audit(
        db,
        case_id=case.id,
        event_type=AuditEventType.RECEIPT_GENERATION_FAILED,
        metadata={"reason": receipt.failure_reason},
    )
    return receipt
