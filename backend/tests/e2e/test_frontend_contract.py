"""Smoke tests for the endpoints added to close the frontend-spec gap
(approvals, settings, metrics) and for the enriched case/receipt fields."""


def test_approvals_lists_only_approval_required_cases(client):
    client.post("/demo/events/replay", json={"payment_id": "pay_smoke_1", "amount": 480000})
    client.post(
        "/demo/events/replay",
        json={"payment_id": "pay_smoke_2", "amount": 1500000, "error_reason": "otp_not_completed"},
    )

    approvals = client.get("/approvals").json()["data"]
    assert len(approvals) == 1
    assert approvals[0]["status"] == "APPROVAL_REQUIRED"
    assert approvals[0]["amount"] == 15000.0


def test_settings_read_only(client):
    response = client.get("/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["approval_threshold_inr"] == 10000
    assert body["meta"]["editable"] is False


def test_metrics_summary_reflects_real_state(client):
    replay = client.post(
        "/demo/events/replay",
        json={"payment_id": "pay_smoke_3", "amount": 480000, "error_reason": "otp_not_completed"},
    )
    case_id = replay.json()["data"]["case_id"]
    client.post("/demo/payment/capture", json={"payment_id": "pay_smoke_3", "amount": 480000})

    summary = client.get("/metrics/summary").json()["data"]
    assert summary["total_cases"] == 1
    assert summary["recovered_cases"] == 1
    assert summary["gross_recovered_amount"] == 4800.0

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["confidence"] in {"HIGH", "MEDIUM", "LOW", "UNKNOWN"}
    assert "recoverability" in case
    assert case["customer"]["masked_email"] == "d***@example.com"


def test_case_detail_has_receipt_history_and_real_payment_method(client):
    case_id = _fail(client, amount=480000, method="card")

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["payment_method"] == "card"
    assert case["expected_net_value"] < case["amount"]  # both in rupees
    assert case["history"][0]["event_type"] == "CASE_CREATED"

    receipt = case["receipt"]
    assert receipt["status"] == "GENERATION_FAILED"  # no LLM key in tests
    assert receipt["narrative"] is None  # and nothing invented in its place
    assert "sha256_hash" not in receipt
    assert receipt["alternatives_considered"][0]["action"] == "WAIT_AND_RECHECK"
    assert receipt["alternatives_considered"][0]["expected_net_value"] < case["expected_net_value"]
    assert all(c["status"] == "PASSED" for c in receipt["policy_checks"])

    listed = client.get("/cases").json()["data"][0]
    assert listed["decision_id"] == receipt["receipt_id"]
    assert client.get(f"/decisions/{listed['decision_id']}").status_code == 200


def test_receipt_shows_why_approval_is_needed(client):
    case_id = _fail(client, amount=1500000)
    checks = client.get(f"/cases/{case_id}").json()["data"]["receipt"]["policy_checks"]
    assert checks[-1]["id"] == "APPROVAL_REQUIRED"
    assert checks[-1]["status"] == "WARNING"


def test_unknown_values_are_null_not_invented(client):
    client.post("/demo/payment/capture", json={"payment_id": "pay_paid", "amount": 480000})
    case_id = _fail(client, payment_id="pay_paid")
    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["status"] == "SUPPRESSED"
    assert case["failure_category"] is None
    assert case["recommended_action"] is None
    assert case["recoverability"] is None


def test_pipeline_metrics_come_from_cases(client):
    _fail(client, amount=480000)
    paid = _fail(client, amount=300000)
    client.post(f"/demo/cases/{paid}/pay")

    rows = {p["pipeline"]: p for p in client.get("/metrics/pipelines").json()["data"]}
    a = rows["PAYMENT_FAILURE"]
    assert (a["total_cases"], a["open_cases"], a["recovered_cases"]) == (2, 1, 1)
    assert a["at_risk_amount"] == 4800.0
    assert a["recovered_amount"] == 3000.0
    assert a["top_reason"] == "CUSTOMER_AUTH_FAILURE"
    assert rows["MANDATE_FAILURE"]["total_cases"] == 0
    assert rows["MANDATE_FAILURE"]["top_reason"] is None


def test_evaluation_metrics_match_the_batch_run(client):
    from app.evaluation.batch_runner import run_batch

    report = run_batch(seed=42, batch_size=500)
    data = client.get("/metrics/evaluation").json()["data"]
    assert data["data_type"] == "SYNTHETIC"
    assert data["model"] == report["model_metrics"]["PAYMENT_FAILURE"]
    assert sum(b["cases"] for b in data["model"]["calibration"]) == data["model"]["evaluated_cases"]
    assert [s["recovery_rate"] for s in data["strategies"]] == [b["recovery_rate"] for b in report["baselines"]]


def test_console_origin_is_allowed_by_default():
    from app.config import Settings

    assert "http://localhost:5173" in Settings(_env_file=None).cors_origin_list


def _fail(client, **fields) -> str:
    return client.post("/demo/events/replay", json=fields).json()["data"]["case_id"]
