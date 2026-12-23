"""Batch evaluation tests (spec section 20.13, T-BATCH-01/02/03/04)."""
from app.evaluation.batch_runner import run_batch


def test_batch01_processes_without_error():
    report = run_batch(seed=42, batch_size=500)
    assert report["cases_processed"] == 500
    assert report["errors"] == 0
    assert report["model_metrics"]["PAYMENT_FAILURE"]["f1"] is not None


def test_batch02_reproducible_with_same_seed():
    first = run_batch(seed=7, batch_size=200)
    second = run_batch(seed=7, batch_size=200)
    assert first["model_metrics"] == second["model_metrics"]
    assert first["baselines"] == second["baselines"]
    assert first["headline"]["revenant_net_recovered"] == second["headline"]["revenant_net_recovered"]


def test_batch03_hybrid_outperforms_contact_all_with_zero_violations():
    report = run_batch(seed=42, batch_size=500)
    hybrid = next(b for b in report["baselines"] if b["policy"] == "revenant_hybrid")
    contact_all = next(b for b in report["baselines"] if b["policy"] == "contact_all")

    assert hybrid["safety_violation_total"] == 0
    assert contact_all["safety_violation_total"] > 0
    assert hybrid["net_recovered_amount"] >= contact_all["net_recovered_amount"]
    assert report["headline"]["revenant_beats_contact_all"] is True


def test_batch04_only_revenant_hybrid_has_zero_safety_violations():
    report = run_batch(seed=42, batch_size=500)
    by_policy = {b["policy"]: b["safety_violation_total"] for b in report["baselines"]}

    assert by_policy["revenant_hybrid"] == 0
    assert by_policy["no_intervention"] == 0  # never contacts anyone, so nothing to violate
    assert by_policy["contact_all"] > 0
    assert by_policy["simple_failure_rule"] > 0
    assert by_policy["ml_without_guardrails"] > 0


def test_batch_dataset_labels_pipeline_a_only():
    report = run_batch(seed=42, batch_size=100)
    assert report["pipeline_coverage"]["PAYMENT_FAILURE"] == 100
    assert report["pipeline_coverage"]["CHECKOUT_ABANDONMENT"] == 0
    assert report["pipeline_coverage"]["MANDATE_FAILURE"] == 0
    assert report["labels"]["data_type"] == "SYNTHETIC"
    assert report["labels"]["evaluation_type"] == "OFFLINE_SIMULATED"
