# Revenant

A payment recovery engine. It detects failed or abandoned payments, picks a recovery step, checks that step against fixed safety rules, and records the result.

**AI explains, rules decide, and people approve large amounts.**

> **Status: demo in progress.** It works with Razorpay, Stripe and PayPal formats, but only against simulated servers so far, and is not ready for real payments. See the [plan](PLAN.md), [progress](PROGRESS.md), and [report with known issues](REPORT.md).

## What it handles

| Pipeline | Starts from | Usual action |
|---|---|---|
| Payment failure | Failed payment webhook | Payment link, wait, or suggest another method |
| Checkout abandonment | Scan every 15 minutes for unpaid orders | Payment link and email |
| Mandate failure | Failed subscription charge | Retry the charge or send a link |

## How it works

```
provider webhook or scan
   -> verify signature, convert to one common event, store it, answer
   -> queue: drop duplicates, retry on errors
   -> score recoverability, find the cause
   -> pick the action with the best expected value
   -> safety gate, with a fraud check --> blocked, or sent for human approval
   -> save the action, then do it (link, email, retry)
   -> confirmed payment, refund or dispute -> double-entry ledger
   -> daily comparison with the provider
```

- **Scoring** uses logistic formulas with hand-set weights. It is not a trained model yet.
- **The LLM** only writes the explanation, email draft and voice script. If it is missing or fails, recovery continues.
- **Every state change** goes through a fixed state machine and is written to an audit log.
- **A case is recovered** only after a confirmed payment, never because a link was sent.

## Safe with money
- **Nothing twice, nothing lost.** Webhooks and actions are queued in the database. An action is saved before the provider is called, and each call carries a key, so repeating it after a crash is harmless.
- **The database prevents duplicates:** one case per order, payment or subscription, and no two changes to one case at the same moment.
- **Double-entry ledger.** Payments, refunds and disputes are transactions that add up to zero. Refunds and lost disputes lower the recovered total.
- **Disputes** hold the money, cancel open links and pause every case of that customer.
- **Reconciliation** compares the ledger with the providers every day and reports differences. A person decides what to do.
- **Work that keeps failing** appears in the console on the Ledger page, with a retry button.

The tests stop the process before and after every database commit and check that the result is the same. See the [report](REPORT.md#tests).

## Fraud check
A failed payment can be a stolen card, or someone testing a list of cards. Sending a recovery link would help them. Before any action, rules in [`fraud.py`](backend/app/services/fraud.py) look at recent attempts by the same customer or card:

| Sign | A person checks | Blocked |
|---|---:|---:|
| Failed payments in 1 hour | 5 | 10 |
| Cards used by one customer in 24 hours | 3 | 5 |
| Customers using one card in 24 hours | 3 | 5 |
| Bank reports the card | as risky | as stolen, lost or fraudulent |
| Many strangers failing with one amount | yes | |
| Over 5 times the customer's usual amount | yes | |

Two signs together also block. If an attack shows only later, the links already sent to it are cancelled.

In a simulation with Stripe and Razorpay, attacks that reuse one email or one card were left with no usable link, and 96.5% of normal customers were not affected. Slow attacks, and attacks with a new card and email each time, are **not** caught. The [report](REPORT.md#fraud-check) has all rates.

It also compares models trained on 283,726 real card payments. They are a benchmark only and decide nothing live.

## Payment providers

| | Razorpay | Stripe | PayPal |
|---|---|---|---|
| Webhook check | HMAC signature | HMAC signature with a time limit | Verified by PayPal's API |
| Recovery link | Payment link | Checkout Session, at most 24 hours | Invoice, does not expire |
| Subscription retry | Razorpay retries by itself | Pays the open invoice | Captures the unpaid balance |
| Customer paid a link for a subscription | Link is sent only after Razorpay stops charging | Invoice marked as paid | Unpaid balance set to 0 |

Each provider is one adapter in [`providers/`](backend/app/providers) behind the same interface, so the pipelines contain no provider-specific code.

- **Demo mode** (`DEMO_MODE=true`) switches on all three with simulated servers. No keys needed. The simulated servers forget everything when the backend restarts.
- **Live mode** switches on only the providers whose keys are set. See [`.env.example`](.env.example). It has not been tried on real accounts yet.

**Currencies:** amounts keep their own currency. The approval limit is in rupees and uses the fixed rates in `INR_RATES`.

## Safety gate
Checks run in [`safety_gate.py`](backend/app/services/safety_gate.py) before any action:

- Case is open for action, not stopped or finished
- Action is allowed for the pipeline
- Payment is not already captured
- No dispute, and the customer has not opted out
- Fraud risk is not high; a medium risk needs human approval
- At most 2 messages per case and 3 per customer in 24 hours, at least 4 hours apart
- No messages from 22:00 to 08:00 in the customer's time zone; they are sent later
- The provider has stopped charging by itself, where a link could make the customer pay twice
- No second active payment link, and the amount is not more than what is owed
- Subscription exists and is not paid, cancelled or expired
- At most 3 attempts, and the case is under 72 hours old
- Recovery score is at least 0.40
- Amounts above ₹10,000, or in a currency with no set rate, need human approval

## Simulation result
500 synthetic payment failures, seed 42:

| Strategy | Recovery rate | Customers contacted | Safety violations |
|---|---:|---:|---:|
| Contact everyone | 56.6% | 500 | 158 |
| **Revenant** | **56.4%** | **389** | **0** |

These come from assumed recovery rates, not real customers. The full table and its limits are in the [report](REPORT.md#simulation-results).

## Run it

**Backend** (Python 3.11 or 3.12). Create `backend/.env`:

```env
DATABASE_URL=sqlite:///./revenant.db
CORS_ORIGINS=http://localhost:5173
DEMO_MODE=true
# Optional, for AI explanations:
LLM_API_KEY=
```

Then:

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:app --reload --port 8000
```

API docs: http://localhost:8000/docs

If your database was created before migrations were added, run `alembic stamp 0001` once, then `alembic upgrade head`.

In demo mode the backend also does the background work. Otherwise run the Celery worker, which needs Redis, or set `WORKER_IN_APP=true`:

```bash
celery -A app.worker.celery_app worker -B
```

**Frontend** (Node 22). It expects the backend at http://localhost:8000; set `VITE_API_BASE_URL` in `frontend/.env` to change that.

```bash
cd frontend
npm install
npm run dev
```

Console: http://localhost:5173. Use **Simulate event** at the top to choose a provider and create a test case. If the backend is down, the console says so.

**Tests:**

```bash
cd backend
python -m pytest
```

The [CI workflow](.github/workflows/ci.yml) runs these on SQLite and PostgreSQL, the migrations on PostgreSQL, and the frontend type check and build.

## Main API routes

| Route | Purpose |
|---|---|
| `POST /webhooks/{provider}` | Receive signed events from `razorpay`, `stripe` or `paypal` |
| `GET /cases`, `GET /cases/{id}` | List cases; view one with its decision, actions and history |
| `POST /cases/{id}/execute`, `/stop`, `/recheck` | Act on a case |
| `GET /approvals`, `POST /approvals/{id}/approve`, `/reject` | Human approval |
| `GET /decisions/{receipt_id}` | Decision explanation |
| `GET /ledger`, `/ledger/balances`, `/ledger/transactions` | Recovered payments, account balances and every transaction |
| `GET /reconciliation`, `POST /reconciliation` | Last comparison with the providers; run one now |
| `GET /queue`, `POST /queue/{kind}/{id}/retry` | Waiting and failed work; try it again |
| `GET /audit` | Audit trail |
| `GET /metrics/summary`, `/metrics/pipelines` | Live totals |
| `GET /metrics/evaluation`, `POST /evaluation/run` | Simulation results |
| `POST /demo/...` | Simulate payments, orders, mandates, refunds, disputes and a card-testing attack (demo mode only) |

There is no login yet, so do not expose the API publicly.

## Tech stack
**Backend:** FastAPI, SQLAlchemy, PostgreSQL or SQLite, Redis, Celery
**Frontend:** React 19, TypeScript, Vite, Tailwind CSS

## Project layout

```
backend/app/
  api/          HTTP routes
  providers/    Razorpay, Stripe and PayPal adapters, and their simulators
  ingestion/    webhooks and their queue
  pipelines/    the three recovery flows
  services/     safety gate, fraud check, actions, ledger, reconciliation, LLM
  ml/           recovery scoring
  evaluation/   recovery and fraud simulations, model benchmark
  domain/       statuses, state machine, currencies
frontend/src/   operator console
```
