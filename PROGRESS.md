# Revenant: Progress

Updated after every change. Newest entry first. The plan is in [PLAN.md](PLAN.md).

## Status

| Phase | Status |
|---|---|
| 1. Make it work and make it honest | Code finished and CI passing; key revocation left |
| 2. Support any payment provider | Not started |
| 3. Make it safe with money | Not started |
| 4. Fraud risk check | Not started |
| 5. Finance-grade controls | Not started |
| 6. Recovery model | Not started |
| 7. Prove it | Not started |

**Tests:** 66 pass, 0 fail (2026-12-23)

**Next:** merge `phase-1-real-data` into `main`, then Phase 2.

**Waiting on the project owner:** revoke the exposed LLM key and put a new one in `.env` and `backend/.env`.

## Log

### 2026-12-23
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
