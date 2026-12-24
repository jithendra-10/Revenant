"""The trained recovery score (Phase 6)."""
import json

import pytest

from app.config import Settings, get_settings
from app.domain.enums import ActionType, BlockReason
from app.evaluation.dataset import generate_dataset
from app.evaluation.metrics import policy_metrics
from app.evaluation.policies import case_features
from app.evaluation.simulator import ground_truth_recoverable
from app.ml import pipeline_a_model as model
from app.ml.features import build_pipeline_a_features
from app.services import safety_gate
from tests.safety.test_safety_gate import DAYTIME_UTC, make_case, make_provider


def features(**changes):
    values = dict(
        failure_code="X", failure_source="customer", payment_method="card", amount=480000,
        num_prior_attempts=0, customer_prior_success_count=0, failed_at=None, root_cause="CUSTOMER_AUTH_FAILURE",
    ) | changes
    result = build_pipeline_a_features(**values)
    result.missing_features = [m for m in result.missing_features if m != "failed_at"]
    return result


def test_the_stored_model_says_it_is_synthetic_and_matches_the_settings():
    stored = json.loads(model.MODEL_FILE.read_text("utf-8"))
    assert stored["version"].endswith("_synthetic")
    assert stored["trained_on"]["data_type"] == "SYNTHETIC"
    # Training chose this limit together with the weights.
    assert Settings(_env_file=None).trained_abstain_threshold == stored["lowest_score_to_act"]


def test_it_predicts_better_than_the_hand_set_weights_on_unseen_cases():
    cases = [c for c in generate_dataset(seed=9001, size=6000) if not c.already_paid]

    def brier(score):
        return sum((score(case_features(c)).score - ground_truth_recoverable(c)) ** 2 for c in cases) / len(cases)

    assert brier(model.score) < brier(model.score_by_hand) - 0.01


def test_it_recovers_no_less_money_and_breaks_no_rule():
    cases = generate_dataset(seed=9002, size=2000)
    settings = Settings(_env_file=None)
    trained = policy_metrics(cases, "revenant_hybrid", settings)
    by_hand = policy_metrics(cases, "revenant_hybrid", settings, model.score_by_hand)
    assert trained["net_recovered_amount"] >= by_hand["net_recovered_amount"]
    assert trained["safety_violation_total"] == 0


def test_the_reason_decides_the_score():
    def score(reason):
        return model.score(features(root_cause=reason)).score

    assert score("TRANSIENT_GATEWAY") > score("INSUFFICIENT_FUNDS") > score("UNKNOWN")


@pytest.mark.parametrize("reason", [None, "DUPLICATE_ATTEMPT", "POLICY_INELIGIBLE", "SOMETHING_NEW"])
def test_a_reason_it_never_saw_counts_as_unknown(reason):
    unknown = model.score(features(root_cause="UNKNOWN")).score
    assert model.score(features(root_cause=reason)).score == unknown
    assert unknown < get_settings().trained_abstain_threshold


def test_missing_information_caps_the_score():
    assert model.score(features(payment_method=None)).score <= 0.55


@pytest.mark.parametrize(
    "version, score, allowed",
    [
        (model.MODEL["version"], 0.27, True),
        (model.MODEL["version"], 0.24, False),
        # Checkouts, subscriptions and older cases keep their own limit.
        (model.HAND_SET_VERSION, 0.27, False),
        ("pipeline_b_logistic_v1", 0.27, False),
        (None, 0.27, False),
    ],
)
def test_each_score_is_judged_by_its_own_limit(version, score, allowed):
    case = make_case(recoverability_score=score, model_version=version)
    result = safety_gate.evaluate(
        case,
        ActionType.CREATE_PAYMENT_LINK,
        provider=make_provider(case.payment_id),
        settings=Settings(_env_file=None),
        now=DAYTIME_UTC,
    )
    assert result.allowed is allowed
    if not allowed:
        assert result.block_reason == BlockReason.CONFIDENCE_BELOW_THRESHOLD


def test_a_live_case_uses_it_and_says_so(client):
    case_id = client.post(
        "/demo/events/replay",
        json={"payment_id": "pay_ml", "amount": 480000, "error_code": "BAD_REQUEST_ERROR", "error_reason": "insufficient_balance"},
    ).json()["data"]["case_id"]
    case = client.get(f"/cases/{case_id}").json()["data"]
    assert case["model_version"] == model.MODEL["version"]
    # About one in four recovers: a low score, and still worth a message.
    assert 0.25 <= case["recoverability"] < 0.40
    assert case["confidence"] == "MEDIUM"
    assert case["status"] == "PAYMENT_PENDING"
    assert "SEND_EMAIL_RECOVERY" in [a["action_type"] for a in case["actions"]]


def test_the_console_gets_the_comparison(client):
    data = client.get("/metrics/evaluation").json()["data"]["model"]
    assert data["trained_on"]["data_type"] == "SYNTHETIC"
    assert data["brier_score"] < data["hand_set_brier_score"]
