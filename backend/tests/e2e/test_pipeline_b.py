"""Pipeline B (checkout abandonment) end-to-end tests (spec section 7.3)."""


def test_checkout_abandonment_full_recovery_loop(client):
    order = client.post("/demo/orders/create", json={"amount": 350000}).json()["data"]
    order_id = order["order_id"]

    scan = client.post("/demo/scanner/run", json={"force": True})
    assert scan.status_code == 200
    assert len(scan.json()["data"]["cases_created"]) == 1

    cases = client.get("/cases", params={"pipeline": "CHECKOUT_ABANDONMENT"}).json()["data"]
    assert len(cases) == 1
    case = cases[0]
    assert case["reference_ids"]["order_id"] == order_id
    assert case["status"] == "PAYMENT_PENDING"
    assert case["active_payment_link_id"] is not None
    assert case["recommended_action"] == "CREATE_PAYMENT_LINK"
    assert case["failure_category"] == "CHECKOUT_ABANDONED"

    capture = client.post(
        "/demo/payment/capture",
        json={"payment_id": "pay_b_full_loop", "order_id": order_id, "amount": 350000},
    )
    assert capture.status_code == 200

    case_after = client.get(f"/cases/{case['id']}").json()["data"]
    assert case_after["status"] == "RECOVERED"

    ledger = client.get("/ledger").json()["data"]
    matching = [e for e in ledger if e["case_id"] == case["id"]]
    assert len(matching) == 1
    assert matching[0]["recovered_amount"] == 3500.0
    assert matching[0]["pipeline"] == "CHECKOUT_ABANDONMENT"


def test_checkout_abandonment_already_paid_suppressed(client):
    order = client.post("/demo/orders/create", json={"amount": 200000}).json()["data"]
    order_id = order["order_id"]

    # Customer paid through another channel before the scan ever runs.
    client.post(
        "/demo/payment/capture", json={"payment_id": "pay_b_prepaid", "order_id": order_id, "amount": 200000}
    )

    scan = client.post("/demo/scanner/run", json={"force": True})
    assert scan.json()["data"]["cases_created"] == []

    cases = client.get("/cases", params={"pipeline": "CHECKOUT_ABANDONMENT"}).json()["data"]
    assert len(cases) == 0


def test_checkout_abandonment_hands_off_to_pipeline_a(client):
    order = client.post("/demo/orders/create", json={"amount": 275000}).json()["data"]
    order_id = order["order_id"]

    replay = client.post(
        "/demo/events/replay",
        json={"order_id": order_id, "amount": 275000, "error_reason": "otp_not_completed"},
    )
    payment_a_case_id = replay.json()["data"]["case_id"]

    scan = client.post("/demo/scanner/run", json={"force": True})
    assert scan.json()["data"]["cases_created"] == []

    abandonment_cases = client.get("/cases", params={"pipeline": "CHECKOUT_ABANDONMENT"}).json()["data"]
    assert len(abandonment_cases) == 0

    payment_failure_cases = client.get("/cases", params={"pipeline": "PAYMENT_FAILURE"}).json()["data"]
    assert len(payment_failure_cases) == 1
    assert payment_failure_cases[0]["id"] == payment_a_case_id


def test_checkout_abandonment_expires_after_monitoring_window(client):
    client.post("/demo/orders/create", json={"amount": 180000})
    client.post("/demo/scanner/run", json={"force": True})

    cases = client.get("/cases", params={"pipeline": "CHECKOUT_ABANDONMENT"}).json()["data"]
    assert len(cases) == 1
    case_id = cases[0]["id"]
    assert cases[0]["status"] == "PAYMENT_PENDING"

    expire = client.post("/demo/scanner/run", json={"force": True, "expire_after_hours": 0.0})
    assert case_id in expire.json()["data"]["cases_expired"]

    case_after = client.get(f"/cases/{case_id}").json()["data"]
    assert case_after["status"] == "ABANDONED_UNRECOVERED"
