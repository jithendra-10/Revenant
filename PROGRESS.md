# Revenant: Progress

Updated after every change. Newest entry first. The plan is in [PLAN.md](PLAN.md).

## Status

| Phase | Status |
|---|---|
| 1. Make it work and make it honest | Code finished and CI passing; key revocation left |
| 2. Support any payment provider | Merged, CI passing; test on real sandboxes left |
| 3. Make it safe with money | Code finished; not in CI yet |
| 4. Fraud risk check | Not started |
| 5. Finance-grade controls | Not started |
| 6. Recovery model | Not started |
| 7. Prove it | Not started |

**Tests:** 274 pass, 0 fail (2026-12-23, local; Phase 3 has not run in CI yet)

**Next:** merge Phase 3, then Phase 4 (fraud risk check).

**Waiting on the project owner:**
- Revoke the exposed LLM key and put a new one in `.env` and `backend/.env`.
- Create Stripe and PayPal test accounts, to try the adapters on the real sandboxes.

## Log

### 2026-12-23
Phase 3, safe with money:
- **Queues in the database.** A webhook is stored and answered at once, then processed. Work that fails is tried again with longer and longer pauses, up to 8 times. After that it is shown in the console, where a person can retry it.
- **No action twice, none lost.** Each action is saved before the provider is called, and every call carries a key that makes a repeat harmless. A worker that stops halfway loses its claim after 3 minutes and another one continues.
- **The database prevents duplicates.** One case per order, payment or subscription, and two people cannot change one case at the same moment. The Redis locks are gone.
- **Double-entry ledger.** Payments, refunds and disputes are balanced transactions. Recovered totals now go down again.
- **Refunds and disputes** for all three providers. An open dispute holds the money, cancels the customer's links and pauses all their cases.
- **Reconciliation** compares the ledger with the providers, once a day or on request. It reports differences and changes nothing.
- **Contact rules.** At most 3 messages per customer in 24 hours, 4 hours apart, never at night in the customer's own time zone. A message that has to wait is sent later by itself.
- **Links** are cancelled at the provider when a case closes. If the customer paid just before, the payment is found and counted.
- **Subscriptions.** A paid link also settles the provider's own invoice (Stripe, PayPal). Razorpay cannot do that, so there the link waits until Razorpay stops charging.
- Paying twice is recorded as money owed back to the customer, not as recovered.
- Old cases are closed after 72 hours, after a last check with the provider.
- The console shows refunds, disputes, account balances, reconciliation and queued work. The demo can refund and dispute.
- Migration `0004` adds the new tables and copies earlier recoveries into the new ledger.

Checks: 133 more tests. They stop the process before and after every database commit, repeat events, run several workers on the same event, send 300 random refunds and disputes, and plant errors for reconciliation to find. The new screens were checked in a browser.

Phase 2, any payment provider:
- One `PaymentProvider` interface with adapters for Razorpay, Stripe and PayPal. The pipelines no longer read any provider's own format.
- Webhooks arrive at `/webhooks/{provider}`. Each adapter checks its provider's own signature.
- The demo runs the real adapter code. Only the provider's server is simulated.
- Razorpay corrected against its docs: the event ID comes from the header, and failed subscription charges are `subscription.pending` and `subscription.halted`. The old mandate retry called a function that does not exist; Razorpay retries by itself.
- Repeated failures of the same payment, order or subscription stay in one case.
- Amounts keep their own currency. The approval limit and totals use fixed rupee rates, and a currency with no rate always needs approval.
- Migration `0003` adds the provider to every table that needs it. Existing rows become Razorpay rows.
- The console shows the provider, formats each currency, and lets you choose a provider in "Simulate event".
- The demo endpoints now return 404 when demo mode is off.
- Without Redis, the app waits for it only once every 30 seconds. Before, every action waited about 2 seconds while holding the database, and overlapping requests could fail with "database is locked".

Checks: added 75 tests, most of them one suite run against all three providers, and ran 12 scenarios (4 per provider) in a browser. CI passed and it was merged.

Phase 1, backend:
- Added Alembic migrations. Docker Compose now runs them at startup.
- The safety gate refuses cases that are stopped, finished or already acted on.
- Requests that do not fit a case's status return 409 instead of 500.
- After approval, the email and voice message now go out with the link. Before, only the link was created.
- Metrics come from the database, and `/metrics/evaluation` from the seeded simulation. No typed-in numbers.
- `GET /cases/{id}` returns the decision receipt, actions and history. Unknown values are null.
- The audit log says "email simulated" or "email failed" when no email was sent.
- The voice script no longer gives the customer their own number as the support line.
- Without Redis, a new case takes about 2 seconds instead of 4.

Phase 1, console:
- Every screen shows backend data. Sample data, invented figures and the fake receipt hash are gone.
- A banner appears when the backend is down, and goes away when it returns.
- Settings are read-only and show the limits in use.
- Removed "Defer" from approvals because it rejected the case.
- One port, 5173. Removed unused packages.

Checks: updated the 10 failing tests to the current API, added 29 more, added a CI workflow, and ran the demo in a browser from a clean copy. The first CI run passed, including the migrations on PostgreSQL.

### 2026-12-22
- Added a topic coverage table to the plan, and refunds, disputes and chargebacks to Phase 3.
- Added PLAN.md, PROGRESS.md and REPORT.md.
- Rewrote the README to describe only what the code does.
- Added a fraud risk check to the plan as Phase 4.
- Removed the hardcoded LLM key from `config.py`, `llm_receipt.py` and the README. With no key set, receipts are marked `LLM_NOT_CONFIGURED` and no call is made.
- Reviewed the codebase. Findings are in REPORT.md.
