"""Metrics API (spec section 14 / FR-17; frontend spec Screen 6).

/summary and /pipelines are computed from this database's own cases.
/evaluation is the offline batch run on synthetic cases, and says so. Nothing
here is a typed-in number. Totals are in rupees: other currencies are converted
at the fixed reference rates, and cases with no rate are counted separately.
"""
from collections import Counter
from functools import lru_cache

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.serializers import paise_to_inr
from app.db.models import AuditLog, RecoveryCase, RecoveryLedger
from app.db.session import get_db
from app.domain.enums import TERMINAL_STATUSES, AuditEventType, CaseStatus, PipelineType
from app.domain.money import to_inr_paise
from app.evaluation.batch_runner import run_batch

router = APIRouter(prefix="/metrics", tags=["metrics"])

_TERMINAL = {s.value for s in TERMINAL_STATUSES}
_RECOVERED = {CaseStatus.RECOVERED.value, CaseStatus.MANDATE_RECOVERED.value}
_ACTED = _RECOVERED | {CaseStatus.ACTION_EXECUTED.value, CaseStatus.PAYMENT_PENDING.value}


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _total_inr(amounts) -> float:
    """Sum of (amount, currency) pairs in rupees, leaving out unknown currencies."""
    return paise_to_inr(sum(to_inr_paise(amount or 0, currency) or 0 for amount, currency in amounts))


def _case_stats(cases: list) -> dict:
    """Totals for a set of case rows. Amounts in rupees."""
    open_cases = [c for c in cases if c.status not in _TERMINAL]
    recovered = [c for c in cases if c.status in _RECOVERED]
    automated = [c for c in cases if c.status in _ACTED and not c.approval_required]
    escalated = [c for c in cases if c.status == CaseStatus.ESCALATED.value]
    return {
        "total_cases": len(cases),
        "open_cases": len(open_cases),
        "recovered_cases": len(recovered),
        "escalated_cases": len(escalated),
        "approval_required_cases": sum(c.status == CaseStatus.APPROVAL_REQUIRED.value for c in cases),
        "at_risk_amount": _total_inr((c.amount, c.currency) for c in open_cases),
        "expected_recovery": _total_inr((c.expected_net_value, c.currency) for c in open_cases),
        "recovery_rate": _rate(len(recovered), len(cases)),
        "automation_rate": _rate(len(automated), len(cases)),
        "escalation_rate": _rate(len(escalated), len(cases)),
    }


def _load_cases(db: Session) -> list:
    return list(
        db.execute(
            select(
                RecoveryCase.pipeline,
                RecoveryCase.status,
                RecoveryCase.amount,
                RecoveryCase.currency,
                RecoveryCase.expected_net_value,
                RecoveryCase.approval_required,
                RecoveryCase.failure_category,
            )
        )
    )


@router.get("/summary")
def get_summary(db: Session = Depends(get_db)):
    cases = _load_cases(db)
    recovered = db.execute(select(RecoveryLedger.recovered_amount, RecoveryLedger.currency))
    safety_blocks = db.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.event_type == AuditEventType.SAFETY_GATE_BLOCKED.value)
    )
    return {
        "data": {
            **_case_stats(cases),
            "gross_recovered_amount": _total_inr(recovered),
            "cases_without_inr_rate": sum(to_inr_paise(1, c.currency) is None for c in cases),
            "safety_gate_blocks": safety_blocks,
        },
        "meta": {"note": "Totals for every case in this database, not the synthetic evaluation."},
    }


@router.get("/pipelines")
def get_pipeline_summaries(db: Session = Depends(get_db)):
    """Per-pipeline breakdown for the Overview and Pipelines screens."""
    cases = _load_cases(db)
    ledger = list(
        db.execute(
            select(
                RecoveryLedger.pipeline,
                RecoveryLedger.recovered_amount,
                RecoveryLedger.currency,
                RecoveryLedger.verified_at,
                RecoveryCase.created_at,
            ).join(RecoveryCase, RecoveryCase.id == RecoveryLedger.case_id)
        )
    )

    result = []
    for pipeline in PipelineType:
        rows = [c for c in cases if c.pipeline == pipeline.value]
        paid = [e for e in ledger if e.pipeline == pipeline.value]
        minutes = [(e.verified_at - e.created_at).total_seconds() / 60 for e in paid]
        causes = Counter(c.failure_category for c in rows if c.failure_category)
        result.append(
            {
                "pipeline": pipeline.value,
                **_case_stats(rows),
                "recovered_amount": _total_inr((e.recovered_amount, e.currency) for e in paid),
                "top_reason": causes.most_common(1)[0][0] if causes else None,
                "avg_recovery_minutes": round(sum(minutes) / len(minutes), 1) if minutes else None,
            }
        )
    return {"data": result}


@lru_cache(maxsize=1)
def _evaluation_report() -> dict:
    # Fixed seed and process-wide settings, so the answer never changes while
    # the process runs.
    return run_batch(seed=42, batch_size=500)


_STRATEGY_NAMES = {
    "no_intervention": "No intervention",
    "contact_all": "Contact everyone",
    "simple_failure_rule": "Simple failure rule",
    "ml_without_guardrails": "Scoring without safety gate",
    "revenant_hybrid": "Revenant",
}


@router.get("/evaluation")
def get_evaluation_metrics():
    """Results of the reproducible synthetic batch run (POST /evaluation/run
    runs it with another seed or size)."""
    report = _evaluation_report()
    return {
        "data": {
            "seed": report["seed"],
            "cases": report["cases_processed"],
            "data_type": report["labels"]["data_type"],
            "note": report["labels"]["note"],
            "model": report["model_metrics"][PipelineType.PAYMENT_FAILURE.value],
            "strategies": [
                {
                    "policy": b["policy"],
                    "name": _STRATEGY_NAMES[b["policy"]],
                    "recovery_rate": b["recovery_rate"],
                    "net_recovered": paise_to_inr(b["net_recovered_amount"]),
                    "contacts": b["contacts_total"],
                    "automation_rate": b["automation_rate"],
                    "escalation_rate": b["escalation_rate"],
                    "abstention_rate": b["abstention_rate"],
                    "safety_violations": b["safety_violation_total"],
                    "violations_by_type": b["safety_violations"],
                }
                for b in report["baselines"]
            ],
        }
    }
