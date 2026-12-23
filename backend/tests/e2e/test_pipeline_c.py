"""Pipeline C (mandate/subscription failure) end-to-end tests (spec sections 10, 21)."""


def test_mandate_retry_full_recovery_loop(client):
    """Transient bank failure -> RETRY_MANDATE (no card change needed)."""
    fail = client.post(
        "/demo/mandates/fail",
        json={
            "subscription_id": "sub_c_retry_loop",
            "amount": 500000,
            "error_reason": "insufficient_balance",
        },
    )
    assert fail.status_code == 200
    case_id = fail.json()["data"]["case_id"]
    assert case_id is not None

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["pipeline"] == "MANDATE_FAILURE"
    assert case["recommended_action"] == "RETRY_MANDATE"
    assert case["failure_category"] == "TRANSIENT_BANK_FAILURE"
    assert case["status"] == "PAYMENT_PENDING"

    success = client.post(
        "/demo/mandates/retry_success", json={"subscription_id": "sub_c_retry_loop", "amount": 500000}
    )
    assert success.status_code == 200

    case_after = client.get(f"/cases/{case_id}").json()["data"]
    assert case_after["status"] == "MANDATE_RECOVERED"

    ledger = client.get("/ledger").json()["data"]
    matching = [e for e in ledger if e["case_id"] == case_id]
    assert len(matching) == 1
    assert matching[0]["recovered_amount"] == 5000.0
    assert matching[0]["pipeline"] == "MANDATE_FAILURE"


def test_mandate_expired_card_uses_payment_link_not_retry(client):
    """A dead card must never be retried -- only a fresh Payment Link helps."""
    fail = client.post(
        "/demo/mandates/fail",
        json={"subscription_id": "sub_c_expired_card", "amount": 350000, "error_reason": "expired_card"},
    )
    case_id = fail.json()["data"]["case_id"]

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["failure_category"] == "EXPIRED_CARD_MANDATE"
    assert case["recommended_action"] == "CREATE_PAYMENT_LINK"
    assert case["active_payment_link_id"] is not None
    assert case["status"] == "PAYMENT_PENDING"

    capture = client.post(
        "/demo/payment/capture", json={"payment_id": "pay_c_link", "case_id": case_id, "amount": 350000}
    )
    assert capture.status_code == 200

    case_after = client.get(f"/cases/{case_id}").json()["data"]
    assert case_after["status"] == "RECOVERED"


def test_mandate_paused_subscription_is_suppressed(client):
    fail = client.post(
        "/demo/mandates/fail",
        json={
            "subscription_id": "sub_c_paused",
            "amount": 400000,
            "subscription_status": "cancelled",
            "error_reason": "insufficient_balance",
        },
    )
    case_id = fail.json()["data"]["case_id"]

    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["status"] == "SUPPRESSED"
    assert case["active_payment_link_id"] is None


def test_mandate_safety_gate_blocks_retry_on_cancelled_subscription():
    """Even if somehow proposed, RETRY_MANDATE must never run against a
    cancelled/expired subscription (spec: never retry cancelled/expired)."""
    from datetime import datetime, timezone

    from app.config import get_settings
    from app.db.models import RecoveryCase
    from app.domain.enums import ActionType, BlockReason, CaseStatus, PipelineType
    from app.providers.registry import get_provider, get_simulator
    from app.providers.simulated import SimulatedFailure
    from app.services import safety_gate
    
    get_simulator("razorpay").fail_subscription(
        SimulatedFailure("insufficient_balance"),
        subscription_id="sub_cancelled_test",
        status="cancelled",
        amount=400000,
        currency="INR",
    )

    case = RecoveryCase(
        id="case_mandate_test",
        pipeline=PipelineType.MANDATE_FAILURE.value,
        status=CaseStatus.ACTION_PROPOSED.value,
        subscription_id="sub_cancelled_test",
        amount=400000,
        currency="INR",
        recoverability_score=0.8,
        contact_count=0,
        attempt_count=0,
        opt_out=False,
        dispute_flag=False,
        created_at=datetime.now(timezone.utc),
    )

    result = safety_gate.evaluate(case, ActionType.RETRY_MANDATE, provider=get_provider("razorpay"), settings=get_settings())
    assert result.allowed is False
    assert result.block_reason == BlockReason.SUBSCRIPTION_INELIGIBLE
