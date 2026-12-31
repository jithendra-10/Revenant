# Revenant: Plan

**Goal:** turn a Razorpay hackathon project into a payment recovery engine that works with any provider, and that holds up in interviews at payment companies and banks.

**Rule for every phase:** a phase is finished when its "done when" line is true and tested. No claim goes in the README before the code supports it.

Status lives in [PROGRESS.md](PROGRESS.md). Findings and results live in [REPORT.md](REPORT.md).

## Topic coverage
What a payments project should cover, and where this one does.

| Topic | Today | Completed in |
|---|---|---|
| Failed payments, abandoned checkouts, subscriptions | Working in the demo | Phase 1 |
| Webhooks, signatures, duplicate protection | Working, with a queue and retries | Phases 2 and 3 |
| Multiple payment providers and currencies | Razorpay, Stripe and PayPal, simulated | Phase 2 |
| Ledger and reconciliation | Double-entry ledger, checked daily against the providers | Phase 3 |
| Refunds, disputes and chargebacks | Working in the demo | Phase 3 |
| Fraud detection | Rules in the safety gate; a trained model as offline benchmark | Phase 4 |
| Human approval | Working, by a separate approver role | Phases 1 and 5 |
| Login, roles, audit and data protection | Four roles, a sealed audit log, encrypted customer data | Phase 5 |
| Machine learning | Recovery score trained on synthetic data; fraud models as offline benchmark | Phases 4 and 6 |
| Monitoring, load testing, deployment | Logs, metrics, a dashboard and a load test; the demo is online | Phase 7 |

## Phase 1: Make it work and make it honest
- [x] Remove the hardcoded LLM key from the code and README
- [x] Revoke the exposed key (project owner, at the provider)
- [x] Replace untrue README claims
- [x] Create database tables with a real Alembic migration
- [x] Use one frontend port everywhere, allowed by CORS
- [x] Use one approval status name in the backend and UI
- [x] Connect receipts to the UI and remove the fake receipt hash
- [x] Show a clear error when the backend is down, instead of silent mock data
- [x] Remove hardcoded numbers from `/metrics/evaluation` and the UI
- [x] Block actions on stopped and finished cases
- [x] Return 409, not 500, when a case is rejected twice
- [x] Fix the 10 failing tests
- [x] Run tests automatically on GitHub

**Done when:** a new clone runs from the README, the full demo uses real backend data, and all tests pass in CI.

## Phase 2: Support any payment provider
- [x] Rename `RazorpayGateway` to a general `PaymentProvider` interface
- [x] Define one internal event format, with a converter per provider
- [x] Check Razorpay event names and the event ID location against its docs
- [x] Add Stripe and PayPal adapters
- [x] Run one shared test suite against every adapter
- [x] Handle currencies other than INR, including the approval limit
- [ ] Try the adapters on the real provider sandboxes (needs the project owner's test accounts)

**Done when:** the same recovery flow passes for all three providers, with no provider-specific code in the pipelines.

## Phase 3: Make it safe with money
- [x] Process webhooks in a background queue, with retries and a failed-event queue
- [x] Prevent duplicate actions with database constraints, not only Redis locks
- [x] Commit the intent to act before calling a provider (outbox pattern)
- [x] Enforce the 24-hour customer contact limit, and add a cooldown
- [x] Retry messages that were blocked by quiet hours
- [x] Cancel the payment link at the provider once a payment succeeds, or once the case is closed
- [x] When a customer pays a link for a failed subscription charge, settle the provider's own invoice too, so they are not charged twice
- [x] Update an open case when the provider stops retrying a subscription
- [x] Use quiet hours in the customer's time zone, not only IST
- [x] Add a double-entry ledger and daily reconciliation
- [x] Handle refunds and partial refunds, so recovered totals go back down
- [x] Handle disputes and chargebacks: pause recovery, reverse the ledger entry and track the outcome

**Done when:** tests that crash or repeat work at each step produce no duplicate action, reconciliation finds planted mismatches, and refunds and chargebacks leave the ledger balanced.

## Phase 4: Fraud risk check
Fraud detection supports recovery; it is not a second product. The question it answers is: *is it safe to help this payment go through?* A failed payment may be a stolen card or card testing, and sending a recovery link would help the attacker.

- [x] Start with rules: many failures in a short time, many cards for one customer, unusual amount
- [x] Store the customer and card history those rules need (providers send no device or IP data)
- [x] Add a fraud check to the safety gate: low risk continues, medium goes to human review, high is blocked
- [x] Show the reasons for each fraud decision
- [x] Train a model on a public dataset and compare it with the rules (only the amount rule can run on that data)
- [x] Report precision, recall, PR-AUC and the cost of false alarms, never accuracy alone

**Known limit:** public fraud datasets do not have the same fields as provider webhooks. The model is therefore an offline benchmark until matching data exists, and the rules make the live decision.

**Done when:** simulated card-testing attacks are blocked, normal customers still get through, and both rates are in REPORT.md.

## Phase 5: Finance-grade controls
- [x] Login and roles (viewer, operator, approver, admin)
- [x] Record the logged-in user as the actor, not a name sent by the client
- [x] Turn demo endpoints off outside demo mode (done in Phase 2)
- [x] Hash-chain the audit log and add a command to verify it
- [x] Protect customer data at rest and in logs

**Done when:** an unauthorised user cannot approve anything, and editing an old audit row is detected.

## Phase 6: Recovery model
- [x] Train a model and compare it with the current hand-set weights
- [x] Use separate training and test data, and report calibration
- [x] Label all synthetic results as synthetic

**Done when:** the model beats the rules on unseen data, or the report says it does not and the rules stay.

## Phase 7: Prove it
- [x] Structured logs, metrics and a dashboard
- [x] Load test with published throughput and latency
- [x] Live demo link: [revenant-demo.onrender.com](https://revenant-demo.onrender.com)
- [ ] A short demo video (the script is ready in [DEMO.md](DEMO.md))

**Done when:** a stranger can open the demo and check every resume number in this repo.

## Phase 8: First impression
- [x] Sample cases in the demo, so that it does not open empty
- [x] Short README with screenshots and a diagram; the details are in [docs/DETAILS.md](docs/DETAILS.md)
- [ ] License and GitHub topics (project owner chooses the license)
- [ ] Connect Render to the public repository (project owner)

**Done when:** a visitor understands the project in one minute.

**Next idea:** try one provider's test mode for real (Stripe or Razorpay).

## Not doing
- More screens or extra LLM features
- Automatic phone calls to customers
- Handling real money or real card data
- Identity checks (KYC), anti-money-laundering, lending or credit scoring: separate products, not part of payment recovery
