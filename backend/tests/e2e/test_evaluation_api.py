"""Batch evaluation API tests (POST /evaluation/run, GET /evaluation/{id}/report)."""


def test_evaluation_run_and_fetch_report(client):
    run = client.post("/evaluation/run", json={"seed": 42, "batch_size": 100})
    assert run.status_code == 200
    body = run.json()["data"]
    run_id = body["run_id"]
    assert body["report"]["cases_processed"] == 100

    fetched = client.get(f"/evaluation/{run_id}/report")
    assert fetched.status_code == 200
    fetched_body = fetched.json()["data"]
    assert fetched_body["run_id"] == run_id
    assert fetched_body["report"]["cases_processed"] == 100


def test_evaluation_report_404_for_unknown_run(client):
    response = client.get("/evaluation/eval_does_not_exist/report")
    assert response.status_code == 404
