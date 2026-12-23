"""Pipeline A end-to-end tests (spec section 20.11, T-E2E-01/04/05/06)."""


def test_e2e01_full_recovery_loop(client):
    replay = client.post(
        "/demo/events/replay",
        json={
            "payment_id": "pay_e2e01",
            "amount": 480000,
            "error_reason": "otp_not_completed",
            "error_source": "customer",
        },
    )
    assert replay.status_code == 200
    case_id = replay.json()["data"]["case_id"]
    assert case_id is not None

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["recommended_action"] == "CREATE_PAYMENT_LINK"
    assert case["failure_category"] == "CUSTOMER_AUTH_FAILURE"
    assert case["status"] == "PAYMENT_PENDING"
    assert case["active_payment_link_id"] is not None

    capture = client.post(
        "/demo/payment/capture", json={"payment_id": "pay_e2e01", "amount": 480000}
    )
    assert capture.status_code == 200

    case_after = client.get(f"/cases/{case_id}").json()["data"]
    assert case_after["status"] == "RECOVERED"

    ledger = client.get("/ledger").json()["data"]
    matching = [entry for entry in ledger if entry["case_id"] == case_id]
    assert len(matching) == 1
    assert matching[0]["recovered_amount"] == 4800.0  # responses use rupees
    assert matching[0]["original_amount"] == 4800.0
    assert matching[0]["status"] == "SIMULATED"  # demo money is never called verified

    events = client.get(f"/cases/{case_id}/events").json()["data"]
    event_types = [e["event_type"] for e in events]
    assert "SAFETY_GATE_PASSED" in event_types
    assert "CASE_RECOVERED" in event_types


def test_e2e04_already_paid_suppression(client):
    payment_id = "pay_e2e04"

    pre_capture = client.post("/demo/payment/capture", json={"payment_id": payment_id, "amount": 480000})
    assert pre_capture.status_code == 200

    replay = client.post(
        "/demo/events/replay",
        json={"payment_id": payment_id, "amount": 480000, "error_reason": "otp_not_completed"},
    )
    assert replay.status_code == 200
    case_id = replay.json()["data"]["case_id"]

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["status"] == "SUPPRESSED"
    assert case["active_payment_link_id"] is None

    ledger = client.get("/ledger").json()["data"]
    assert all(entry["case_id"] != case_id for entry in ledger)


def test_e2e05_high_value_requires_approval(client, approver):
    replay = client.post(
        "/demo/events/replay",
        json={
            "payment_id": "pay_e2e05",
            "amount": 1500000,
            "error_reason": "otp_not_completed",
            "error_source": "customer",
        },
    )
    case_id = replay.json()["data"]["case_id"]

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["status"] == "APPROVAL_REQUIRED"
    assert case["approval_required"] is True
    assert case["active_payment_link_id"] is None

    approve = approver.post(f"/cases/{case_id}/approve", json={"actor": "test_operator", "reason": "reviewed"})
    assert approve.status_code == 200

    case_after = client.get(f"/cases/{case_id}").json()["data"]
    assert case_after["status"] == "PAYMENT_PENDING"
    assert case_after["active_payment_link_id"] is not None

    events = client.get(f"/cases/{case_id}/events").json()["data"]
    event_types = [e["event_type"] for e in events]
    assert "APPROVAL_REQUESTED" in event_types
    assert "APPROVED" in event_types

    # Approval covers the whole recovery: the message goes out with the link.
    actions = [a["action_type"] for a in case_after["actions"]]
    assert "CREATE_PAYMENT_LINK" in actions
    assert "SEND_EMAIL_RECOVERY" in actions
    # No email key in tests, so the log must not claim an email was sent.
    assert "EMAIL_SIMULATED" in event_types
    assert "EMAIL_SENT" not in event_types


def test_e2e06_low_confidence_abstention(client):
    replay = client.post(
        "/demo/events/replay",
        json={
            "payment_id": "pay_e2e06",
            "amount": 1500000,
            "error_code": "SOME_UNRECOGNIZED_CODE",
            "error_source": "business",
            "error_reason": "unclear_issue",
            "error_step": "processing",
        },
    )
    case_id = replay.json()["data"]["case_id"]

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["recoverability"] < 0.40
    assert case["status"] == "ESCALATED"
    assert case["active_payment_link_id"] is None

    ledger = client.get("/ledger").json()["data"]
    assert all(entry["case_id"] != case_id for entry in ledger)
