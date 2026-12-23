# Revenant: Progress

Updated after every change. Newest entry first. The plan is in [PLAN.md](PLAN.md).

## Status

| Phase | Status |
|---|---|
| 1. Make it work and make it honest | Code finished and CI passing; key revocation left |
| 2. Support any payment provider | Code finished; test on real sandboxes left |
| 3. Make it safe with money | Not started |
| 4. Fraud risk check | Not started |
| 5. Finance-grade controls | Not started |
| 6. Recovery model | Not started |
| 7. Prove it | Not started |

**Tests:** 141 pass, 0 fail (2026-12-23, local; Phase 2 has not run in CI yet)

**Next:** merge Phase 2, then Phase 3.

**Waiting on the project owner:**
- Revoke the exposed LLM key and put a new one in `.env` and `backend/.env`.
- Create Stripe and PayPal test accounts, to try the adapters on the real sandboxes.

## Log

### 2026-12-23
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

Checks: added 75 tests, most of them one suite run against all three providers, and ran 12 scenarios (4 per provider) in a browser.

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
