# Revenant: Progress

Updated after every change. Newest entry first. The plan is in [PLAN.md](PLAN.md).

## Status

| Phase | Status |
|---|---|
| 1. Make it work and make it honest | Merged, CI passing |
| 2. Support any payment provider | Merged, CI passing; test on real sandboxes left |
| 3. Make it safe with money | Merged, CI passing |
| 4. Fraud risk check | Merged, CI passing |
| 5. Finance-grade controls | Merged, CI passing |
| 6. Recovery model | Merged, CI passing |
| 7. Prove it | Merged, CI passing, demo online. Video left |
| 8. First impression | Code finished, in review. License and Render connection left |

**Tests:** 403 pass, 0 fail (2026-12-31, on SQLite on the development machine). The last CI run had 397.

**Next:** record the video (project owner).

**Waiting on the project owner:**
- Connect Render to the public repository, or the demo does not get these changes.
- Record the video. The script is in [DEMO.md](DEMO.md).
- Choose a license.
- Create Stripe and PayPal test accounts, to try the adapters on the real sandboxes.

## Log

### 2026-12-31
Phase 8, first impression:
- **The demo opened empty.** It now makes 17 sample cases when it starts. They are real webhooks from the simulated providers, not rows written to the tables, so the ledger and audit log are right too.
- **README** cut from 2,200 to about 700 words, with a diagram and screenshots. The rest moved to [docs/DETAILS.md](docs/DETAILS.md).
- **Overview:** the status is no longer cut off, and services that are switched off no longer look like errors.

### 2026-12-24
The repository is public. It was started again from the state of 2026-12-23, without the earlier drafts. The commits of all seven phases are kept; their pull requests are not.

Fixed a test that failed whenever it ran between 22:00 and 08:00 in India, because its setup used the real time of day.

The demo is online at [revenant-demo.onrender.com](https://revenant-demo.onrender.com), on Render's free plan. Checked there: all four roles can sign in, a Razorpay and a Stripe failure each open a case, every screen loads without errors, and signed-out requests are refused.

The project owner deleted the exposed LLM key at the provider. It is also gone from both `.env` files. Without a key, the AI-written text is skipped.

Phase 7, prove it:
- **Request ids** link the answer, the log lines and the audit entries of one request. Logs can be JSON.
- **Monitoring screen** and a Prometheus endpoint: failed and waiting work, webhook times, errors and the speed of each route. No new package.
- **Load test** with one command. It counts waiting time, sends some webhooks twice, and checks at the end that nothing was lost or doubled.
- **It found a real problem.** On SQLite, 20 webhooks per second were answered after up to 28 seconds, because every webhook was processed at once and slowed down the answers. Now a few workers go through the queue. At up to 20 per second, 95% of the answers take under half a second, and the rest of the work waits safely in the database.
- **Demo container.** The backend can serve the console, so one address is enough. CI builds and starts it.
- **For a public demo:** a demo account that a visitor switched off works again at the next sign-in, and the size of a simulation run is limited.

Checks: 16 more tests, the load test on SQLite, and the console served by the backend in a browser. In CI: all tests on both databases, the load test on PostgreSQL with one and three processes (605 webhooks, 605 cases each), and the demo container.

Phase 6, recovery model:
- **Trained model** for failed payments: a logistic regression on the failure reason and the size of the amount. It replaces the hand-set weights, because it predicts better on unseen data and recovers no less money. Both rules were fixed before the test data was used.
- **Separate data** for training, tuning and testing, 50,000 synthetic cases in all.
- **Its own minimum score.** The new scores are lower because they are closer to the real chance. With the old minimum of 0.40, Revenant would have stopped helping customers with too little money or an expired card, and recovered 6% less. The minimum is now 0.25 for this model. Checkouts and subscriptions keep 0.40.
- **Synthetic is written on it:** in the model's version name, which is shown on every case and receipt, in the console and in the docs.
- The app needs no new package. The model is a small file of weights, and scikit-learn is only needed to train it again.
- What did not improve: the money recovered. A plain average per failure reason also predicts just as well.

Checks: 16 more tests, and the Analytics and Settings screens in a browser. CI passed on SQLite and PostgreSQL, and it was merged.

### 2026-12-23
Phase 5, finance-grade controls:
- **Login and four roles.** Viewer, operator, approver and admin. Operators cannot approve, approvers cannot work on cases, and admins only manage accounts. Every route is closed unless it is listed as open.
- **Real names in the audit log.** Approvals, rejections, stops, retries and rechecks are recorded under the signed-in user. A name sent by the client is ignored. Refused attempts, sign-ins and account changes are recorded too.
- **Sealed audit log.** Every entry is numbered and carries a keyed hash of itself and the entry before it. `python -m app.manage verify-audit` and a button in the console find the first changed, removed or inserted entry.
- **Customer data encrypted** in the database: emails, phone numbers and original webhooks. Lookups use a keyed hash. Outside demo mode the app does not start without `DATA_KEY`.
- **Logs** no longer contain emails or phone numbers, also not in tracebacks and stored errors.
- **Console.** Sign-in page, sign-out, buttons only for what your role may do, and an accounts section for admins.
- **Demo.** One click per role, without passwords. These accounts stop working when demo mode is off.
- Migration `0006` adds the accounts, encrypts existing customer data and seals the existing audit log. One new package, `cryptography`: run `pip install -r requirements.txt` again.

Checks: 59 more tests, including every route with every role and a migration of old data. The sign-in, a refused approval, an approval, and an audit entry edited directly in the database were checked in a browser. The fraud simulation gives the same numbers as before. CI passed the backend on SQLite and PostgreSQL. The first frontend check failed: the project has no React type definitions, and the development machine found some outside the project. Fixed in `App.tsx`; CI then passed and it was merged.

Phase 4, fraud risk check:
- **Rules** look at recent payment attempts by the same customer or with the same card: many failures, many cards, many customers on one card, one amount failing for many strangers, an unusual amount, and cards the bank reports as stolen.
- **Safety gate.** Low risk continues. Medium risk waits for a person. High risk is blocked, and nobody can approve it.
- **Links are taken back.** If later attempts reveal an attack, the links already sent to it are cancelled.
- **Reasons** are shown on the case, in the approval window and in the audit log. Customer messages are told never to mention fraud.
- **History.** Every payment attempt is stored, with the card or UPI ID only as a hash. Migration `0005` adds the table.
- **Demo.** "Simulate event" can run a card-testing attack.
- **Attack simulation** measures both sides: attacks stopped, and normal customers held up.
- **Model benchmark** on 283,726 real card payments. It does not decide anything live.
- Links that must not be paid are now cancelled right after the event, also those of other cases. Before, they waited for the background worker.

Checks: 32 more tests, the simulation with each provider, and the new screens in a browser. The recovery simulation gives the same numbers as before. CI passed on SQLite and PostgreSQL, and it was merged.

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

Checks: 133 more tests. They stop the process before and after every database commit, repeat events, run several workers on the same event, send 300 random refunds and disputes, and plant errors for reconciliation to find. The new screens were checked in a browser. CI passed on SQLite and PostgreSQL, and it was merged.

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
