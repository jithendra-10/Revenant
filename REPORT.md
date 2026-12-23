# Revenant: Report

What was checked, what was found and what the numbers are. Last updated 2026-12-23.

## Summary
The backend design is sound: fixed rules decide, the LLM only explains, and people approve large amounts. The same recovery flow now works for Razorpay, Stripe and PayPal, and all tests pass. It is still a demo: payments are simulated, there is no login, and Phase 3 must close the gaps in handling money.

## Simulation results
Synthetic data, Pipeline A only, 500 cases, seed 42.

| Strategy | Recovery rate | Customers contacted | Safety violations |
|---|---:|---:|---:|
| No intervention | 43.2% | 0 | 0 |
| Contact everyone | 56.6% | 500 | 158 |
| Simple failure rule | 52.4% | 324 | 107 |
| Scoring without safety gate | 56.6% | 484 | 153 |
| **Revenant** | **56.4%** | **389** | **0** |

Revenant recovers about as much as contacting everyone, with 22% fewer contacts and no safety violations.

**Limits**
- Recovery chances are assumptions written into the simulator, not measured from real customers.
- "No intervention" is high partly because about 15% of cases are already paid and count as recovered.
- High-value cases are treated as if a person always approves them.
- Violations are counted by the same rules the safety gate enforces, so zero is expected by design.

**Recovery score quality:** precision 0.49, recall 0.94, F1 0.65, Brier score 0.241. Always predicting 50% gives a Brier score of 0.25, so the score is barely better than a coin flip. It uses hand-set weights, not a trained model.

Run it from `backend/`:

```bash
python -c "from app.evaluation.batch_runner import run_batch; import json; print(json.dumps(run_batch(seed=42, batch_size=500), indent=2))"
```

## Tests
141 pass and 0 fail, on Python 3.12 with the network blocked and the pinned dependencies. Phase 2 has not run in CI yet; the last CI run was Phase 1, with 66 tests.

One suite ([`test_every_provider.py`](backend/tests/providers/test_every_provider.py)) runs against all three providers. It sends signed webhooks in each provider's own format and covers forged and repeated events, all three pipelines, approval, missed webhooks and provider outages.

Checked in a browser, from a clean copy with a new SQLite database:
- All three pipelines, from failure to recovery, for each provider
- Approval of a high-value case, and stopping one
- A duplicate event, and a payment with no waiting case
- The backend going down and coming back
- All ten screens in Phase 1; Phase 2 rechecked the overview, cases, case detail, approval and ledger

**Not checked yet**
- Docker Compose, and the app itself on PostgreSQL (CI checks only the migrations there)
- Real Razorpay, Stripe and PayPal servers. The adapters and the simulated servers were both written from the provider docs, so a misread doc would be wrong in both and the tests would not show it.
- Real email, voice and LLM calls

## Open issues

| # | Severity | Issue | Phase |
|---|---|---|---|
| 1 | Critical | An LLM key is in git history and must be revoked | 1 |
| 3 | High | No login: anyone who can reach the API can approve cases | 5 |
| 5 | High | Provider calls happen before the database commit, so an error can leave an action with no record | 3 |
| 20 | High | A payment link for a failed subscription charge does not settle the provider's own invoice, so a customer could pay twice | 3 |
| 21 | Medium | PayPal invoices used as payment links never expire and are not cancelled when a case closes | 3 |
| 22 | Medium | Quiet hours use IST for every customer | 3 |
| 23 | Medium | An open case is not updated when the provider stops retrying a subscription | 3 |
| 24 | Low | Rupee rates are fixed settings, not live rates | None planned |
| 12 | Medium | The 24-hour customer contact limit is never enforced | 3 |
| 13 | Medium | Emails blocked by quiet hours are never retried | 3 |
| 14 | Medium | If Redis is down, locks only work inside one process | 3 |
| 17 | Medium | Refund and chargeback events are ignored, so recovered totals can be too high | 3 |
| 18 | Low | The UI has no React type definitions, so the type check misses some mistakes | 7 |
| 19 | Low | `frontend/bun.lock` is out of date; the project uses npm | 7 |

## Fixed
| Date | Issue |
|---|---|
| 2026-12-23 | Razorpay webhooks were refused because the event ID was expected in the body, not the header (#8) |
| 2026-12-23 | `subscription.charged.failed` is not a Razorpay event, so real failed charges were ignored (#9) |
| 2026-12-23 | The live Razorpay mandate retry called a function its SDK does not have |
| 2026-12-23 | Other currencies were compared with the ₹ approval limit without conversion |
| 2026-12-23 | Without Redis, overlapping requests could fail with "database is locked" |
| 2026-12-23 | A new database had no tables |
| 2026-12-23 | A stopped case could still act |
| 2026-12-23 | Approval Center was empty with live data |
| 2026-12-23 | The UI port was not allowed by the backend, so it silently showed sample data |
| 2026-12-23 | Hardcoded numbers in `/metrics/evaluation` and across the UI |
| 2026-12-23 | Fake receipt hash, and receipts that never loaded |
| 2026-12-23 | Rejecting a case twice returned 500 |
| 2026-12-23 | Settings edits only changed sample data |
| 2026-12-23 | Approved high-value cases never got their email |
| 2026-12-23 | The audit log said "email sent" for simulated and failed emails |
| 2026-12-23 | The voice script gave customers their own number as the support line |
| 2026-12-22 | Hardcoded LLM key removed from current files |
| 2026-12-22 | README claims that did not match the code |
