# Revenant: Report

What was checked, what was found and what the numbers are. Last updated 2026-12-23.

## Summary
The backend design is sound: fixed rules decide, the LLM only explains, and people approve large amounts. The same recovery flow now works for Razorpay, Stripe and PayPal, and all tests pass. Crashes and repeated events no longer lose or double an action, and refunds and disputes are booked. It is still a demo: payments are simulated and there is no login.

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
274 pass and 0 fail, on Python 3.12 with SQLite, the network blocked and the pinned dependencies. Phase 3 has not run in CI yet; the last CI run was Phase 2, with 141 tests.

One suite ([`test_every_provider.py`](backend/tests/providers/test_every_provider.py)) runs against all three providers. It sends signed webhooks in each provider's own format and covers forged and repeated events, all three pipelines, approval, missed webhooks and provider outages.

The [money tests](backend/tests/money) check the goal of Phase 3:

| Goal | How it is tested | Result |
|---|---|---|
| A crash causes no duplicate and no lost work | The process is stopped before and after every database commit, for a failed payment and for a received payment, with each provider | One case, one link, one message, one ledger entry each time |
| Repeats and parallel work are harmless | The same event twice, 5 workers on one event, 4 events for one order at once, 4 approvals at once | One action |
| Reconciliation finds errors | Lost webhooks (payment, refund, dispute), a changed amount, broken books, an unknown payment, failed work | Every planted error found, none in clean books |
| The ledger stays balanced | 300 random refunds and disputes, some sent twice | Balanced, and no payment gives back more than was paid |

Checked in a browser, from a clean copy with a new SQLite database:
- All three pipelines, from failure to recovery, for each provider
- Approval of a high-value case, and stopping one
- A duplicate event, and a payment with no waiting case
- The backend going down and coming back
- All ten screens in Phase 1; Phase 2 rechecked the overview, cases, case detail, approval and ledger
- Phase 3: refund, lost and won dispute, balances, a planted mismatch, retrying a failed event, settings, and the background worker finishing abandoned work

**Not checked yet**
- Docker Compose and the Celery worker
- The app on PostgreSQL. CI is now set to run the tests there too, which matters because locks work differently than in SQLite.
- Real Razorpay, Stripe and PayPal servers. The adapters and the simulated servers were both written from the provider docs, so a misread doc would be wrong in both and the tests would not show it.
- Real email, voice and LLM calls. The email service is now called directly with a key against repeats; that request has not been tried on a real account.

## Open issues

| # | Severity | Issue | Phase |
|---|---|---|---|
| 1 | Critical | An LLM key is in git history and must be revoked | 1 |
| 3 | High | No login: anyone who can reach the API can approve cases | 5 |
| 25 | Medium | Reconciliation reports differences, but correcting them means sending the event again from the provider's dashboard | 7 |
| 26 | Low | Reconciliation knows only our own cases. It does not read bank payouts or provider fees | None planned |
| 27 | Low | PayPal does not say how much of a partly refunded payment was refunded, so those payments cannot be fully checked | None planned |
| 24 | Low | Rupee rates are fixed settings, not live rates | None planned |
| 18 | Low | The UI has no React type definitions, so the type check misses some mistakes | 7 |
| 19 | Low | `frontend/bun.lock` is out of date; the project uses npm | 7 |

## Fixed
| Date | Issue |
|---|---|
| 2026-12-23 | An error could leave a provider action with no record (#5) |
| 2026-12-23 | The 24-hour contact limit was never enforced (#12), and messages blocked at night were never sent (#13) |
| 2026-12-23 | Without Redis, locks only worked inside one process (#14) |
| 2026-12-23 | Refunds and chargebacks were ignored, so recovered totals were too high (#17) |
| 2026-12-23 | A customer could pay a failed subscription charge twice (#20) |
| 2026-12-23 | Links stayed open after a case closed, PayPal's for ever (#21) |
| 2026-12-23 | Quiet hours used Indian time for everyone (#22) |
| 2026-12-23 | A case did not notice that the provider had stopped charging (#23) |
| 2026-12-23 | A second failure after a recovery could open a new case for the same payment |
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
