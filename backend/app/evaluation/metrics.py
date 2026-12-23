"""Batch evaluation metrics (spec sections 14, 20.13, 30)."""
from app.config import Settings
from app.evaluation.dataset import SyntheticCase
from app.evaluation.policies import BATCH_REFERENCE_TIME, POLICIES, PolicyDecision
from app.evaluation.simulator import ground_truth_recoverable, simulate_outcome
from app.ml import pipeline_a_model
from app.ml.features import build_pipeline_a_features


def _model_metrics(cases: list[SyntheticCase]) -> dict:
    """Precision/recall/F1/Brier for the recoverability model, scored
    against a fixed ground-truth label. Already-paid cases are excluded --
    they exist to test suppression behavior, not model accuracy.
    """
    y_true: list[bool] = []
    y_pred: list[bool] = []
    briers: list[float] = []
    scores: list[float] = []

    for case in cases:
        if case.already_paid:
            continue
        features = build_pipeline_a_features(
            failure_code=case.failure_code,
            failure_source=case.failure_source,
            payment_method="upi",
            amount=case.amount,
            num_prior_attempts=0,
            customer_prior_success_count=0,
            failed_at=BATCH_REFERENCE_TIME,
            now=BATCH_REFERENCE_TIME,
        )
        score = pipeline_a_model.score(features).score
        truth = ground_truth_recoverable(case)
        scores.append(score)
        y_true.append(truth)
        y_pred.append(score >= 0.5)
        briers.append((score - (1.0 if truth else 0.0)) ** 2)

    tp = sum(1 for t, p in zip(y_true, y_pred) if t and p)
    fp = sum(1 for t, p in zip(y_true, y_pred) if not t and p)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t and not p)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    brier = sum(briers) / len(briers) if briers else 0.0

    # Calibration: of the cases scored around X%, how many really recovered?
    calibration = []
    for i in range(5):
        bucket = [(s, t) for s, t in zip(scores, y_true) if min(int(s * 5), 4) == i]
        if bucket:
            calibration.append(
                {
                    "bucket": f"{i * 20}-{(i + 1) * 20}%",
                    "cases": len(bucket),
                    "predicted": round(sum(s for s, _ in bucket) / len(bucket), 4),
                    "actual": round(sum(1 for _, t in bucket if t) / len(bucket), 4),
                }
            )

    return {
        "model_version": pipeline_a_model.MODEL_VERSION,
        "evaluated_cases": len(y_true),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "brier_score": round(brier, 4),
        "calibration": calibration,
    }


def _policy_metrics(cases: list[SyntheticCase], policy_name: str, settings: Settings) -> dict:
    policy_fn = POLICIES[policy_name]
    total = len(cases)
    recovered_count = 0
    gross_recovered = 0
    action_cost_total = 0
    contacts_total = 0
    automated_count = 0
    escalated_count = 0
    abstained_count = 0
    violation_counts: dict[str, int] = {}

    for case in cases:
        decision: PolicyDecision = policy_fn(case, settings=settings)
        outcome = simulate_outcome(case, decision)

        if decision.contacted:
            contacts_total += 1
        if decision.automated:
            automated_count += 1
        if decision.escalated_for_approval:
            escalated_count += 1
        if decision.abstained:
            abstained_count += 1
        for violation in decision.safety_violations:
            violation_counts[violation] = violation_counts.get(violation, 0) + 1

        if outcome.recovered:
            recovered_count += 1
            gross_recovered += outcome.recovered_amount
        action_cost_total += outcome.action_cost

    net_recovered = gross_recovered - action_cost_total

    return {
        "policy": policy_name,
        "cases": total,
        "recovered_cases": recovered_count,
        "recovery_rate": round(recovered_count / total, 4) if total else 0.0,
        "gross_recovered_amount": gross_recovered,
        "action_cost_total": action_cost_total,
        "net_recovered_amount": net_recovered,
        "contacts_total": contacts_total,
        "contacts_per_recovery": round(contacts_total / recovered_count, 3) if recovered_count else None,
        "automation_rate": round(automated_count / total, 4) if total else 0.0,
        "escalation_rate": round(escalated_count / total, 4) if total else 0.0,
        "abstention_rate": round(abstained_count / total, 4) if total else 0.0,
        "safety_violations": violation_counts,
        "safety_violation_total": sum(violation_counts.values()),
    }


def build_report(cases: list[SyntheticCase], *, seed: int, settings: Settings) -> dict:
    category_distribution: dict[str, int] = {}
    for case in cases:
        category_distribution[case.category.value] = category_distribution.get(case.category.value, 0) + 1

    baselines = [_policy_metrics(cases, name, settings) for name in POLICIES]
    hybrid = next(b for b in baselines if b["policy"] == "revenant_hybrid")
    contact_all = next(b for b in baselines if b["policy"] == "contact_all")

    return {
        "seed": seed,
        "cases_processed": len(cases),
        "errors": 0,
        "pipeline_coverage": {"PAYMENT_FAILURE": len(cases), "CHECKOUT_ABANDONMENT": 0, "MANDATE_FAILURE": 0},
        "category_distribution": category_distribution,
        "already_paid_cases": sum(1 for c in cases if c.already_paid),
        "opt_out_cases": sum(1 for c in cases if c.opt_out),
        "dispute_cases": sum(1 for c in cases if c.dispute_flag),
        "high_value_cases": sum(1 for c in cases if c.amount > settings.approval_threshold_paise),
        "model_metrics": {"PAYMENT_FAILURE": _model_metrics(cases)},
        "baselines": baselines,
        "headline": {
            "revenant_net_recovered": hybrid["net_recovered_amount"],
            "contact_all_net_recovered": contact_all["net_recovered_amount"],
            "revenant_beats_contact_all": hybrid["net_recovered_amount"] > contact_all["net_recovered_amount"],
            "revenant_safety_violations": hybrid["safety_violation_total"],
        },
        "labels": {
            "data_type": "SYNTHETIC",
            "evaluation_type": "OFFLINE_SIMULATED",
            "note": (
                "Payment failures only: the simulator does not generate checkout or "
                "mandate cases yet. Recovery/uplift probabilities per "
                "failure category are documented business assumptions for offline "
                "simulation, not measured production rates (spec section 10.5: causal "
                "uplift cannot be proven without a live controlled rollout)."
            ),
        },
    }
