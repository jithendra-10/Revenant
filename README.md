# Revenant

A payment recovery engine. It detects failed or abandoned payments, picks a recovery step, checks that step against fixed safety rules, and records the result.

**AI explains, rules decide, and people approve large amounts.**

**[Open the live demo](https://revenant-demo.onrender.com)** and choose a role; no account is needed. Payments are simulated. After a quiet time it needs about a minute to wake up, and it then starts empty.

> **Status: demo in progress.** It works with Razorpay, Stripe and PayPal formats, but only against simulated servers so far, and is not ready for real payments. See the [plan](PLAN.md), [progress](PROGRESS.md), [report with known issues](REPORT.md) and [how the demo is hosted](DEMO.md).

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

- **Scoring.** Failed payments are scored by a trained logistic regression, checkouts and subscriptions by formulas with hand-set weights. The training data is **synthetic**, so the model has not been shown to work on real customers.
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

## Security
| Role | May |
|---|---|
| Viewer | See everything, change nothing |
| Operator | Work on cases: run, stop, recheck, retry |
| Approver | Approve or reject, and nothing else |
| Admin | Manage accounts, and nothing else |

- **Separate duties.** Nobody who works on a case can approve it, and an admin cannot approve either. The server checks this on every request and records refused attempts.
- **The audit log names the signed-in user.** A name sent with a request is ignored.
- **Changes to the audit log are found.** Each entry carries a keyed hash of its content and of the entry before it. `python -m app.manage verify-audit` or **Check for changes** in the console names the first entry that was changed or removed.
- **Customer data is encrypted in the database** (AES-256-GCM): emails, phone numbers and the original webhooks. Customers are looked up by a keyed hash. Emails and phone numbers are removed from logs, stored errors and the audit log.
- **Sign-in:** passwords stored with scrypt, 5 tries and then a 15-minute lock, sessions of 8 hours that end at once when an account changes.

The limits are in the [report](REPORT.md#security).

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
- Recovery score is at least 0.25 for failed payments and 0.40 for the rest, which use a different score
- Amounts above ₹10,000, or in a currency with no set rate, need human approval

## Monitoring and load
- **One id per request.** It is in the answer, in every log line and in every audit entry the request causes. Logs are JSON outside demo mode.
- **Monitoring** in the console shows failed and waiting work, how long webhooks take, errors, and the speed of each route. Prometheus can read the same at `/monitoring/prometheus` with a `METRICS_TOKEN`.
- **Health checks:** `/health` says the process runs, `/health/ready` that the database answers too.
- **Load test:** `python -m app.evaluation.load_test` sends signed webhooks at a fixed rate and then checks that none was lost or handled twice. On a laptop with SQLite, up to 20 webhooks per second were answered with 95% under half a second. Roughly 10 per second or a little less can be fully processed; the rest waits in the queue. In CI on PostgreSQL, 40 per second were answered with 95% under 0.2 seconds, and one process kept up with 10 per second. See the [report](REPORT.md#load-test).

## Simulation result
500 synthetic payment failures, seed 42:

| Strategy | Recovery rate | Customers contacted | Safety violations |
|---|---:|---:|---:|
| Contact everyone | 56.6% | 500 | 158 |
| **Revenant** | **56.4%** | **389** | **0** |

These come from assumed recovery rates, not real customers. The full table and its limits are in the [report](REPORT.md#simulation-results).

## Recovery model
Trained on 17,000 synthetic cases and tested on 16,948 others:

| | Brier score (lower is better) | Gap between predicted and real recovery |
|---|---:|---:|
| Hand-set weights | 0.241 | 6.0 points |
| **Trained model** | **0.221** | **0.7 points** |

It predicts better but recovers the same amount of money, because contacting a customer costs so little that both contact the same people. The [report](REPORT.md#recovery-model) explains this, and why it does not prove anything about real customers.

## Run it

**Only a look?** With Docker: `docker build -t revenant-demo .`, then `docker run -p 10000:10000 revenant-demo`, and open http://localhost:10000.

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

**Signing in:** in demo mode, choose a role on the sign-in page; no account is needed. Those demo accounts stop working when demo mode is off.

**Outside demo mode**, do this first:
1. Set `DATA_KEY`, before the first `alembic upgrade head`. Make one with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and keep a copy: without it the encrypted data is lost. Start with a new database, because one made in demo mode uses the public demo key.
2. Create the first admin: `python -m app.manage create-user NAME --role admin`. That admin adds the others under **Settings**.
3. Use HTTPS. The session cookie is not sent without it, except on localhost.

If your database was created before migrations were added, run `alembic stamp 0001` once, then `alembic upgrade head`.

In demo mode the backend also does the background work. Otherwise run the Celery worker, which needs Redis, or set `WORKER_IN_APP=true`:

```bash
celery -A app.worker.celery_app worker -B
```

**Frontend** (Node 22). It expects the backend at port 8000 on the same host name; set `VITE_API_BASE_URL` in `frontend/.env` to change that.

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

The [CI workflow](.github/workflows/ci.yml) runs these on SQLite and PostgreSQL, the migrations on PostgreSQL, the load test on PostgreSQL, the demo container, and the frontend type check and build.

## Main API routes

| Route | Purpose |
|---|---|
| `POST /webhooks/{provider}` | Receive signed events from `razorpay`, `stripe` or `paypal` |
| `POST /auth/login`, `/auth/logout`, `/auth/password` | Sign in and out, change your password |
| `GET /users`, `POST /users`, `PATCH /users/{id}` | Accounts (admins only) |
| `GET /cases`, `GET /cases/{id}` | List cases; view one with its decision, actions and history |
| `POST /cases/{id}/execute`, `/stop`, `/recheck` | Act on a case |
| `GET /approvals`, `POST /approvals/{id}/approve`, `/reject` | Human approval |
| `GET /decisions/{receipt_id}` | Decision explanation |
| `GET /ledger`, `/ledger/balances`, `/ledger/transactions` | Recovered payments, account balances and every transaction |
| `GET /reconciliation`, `POST /reconciliation` | Last comparison with the providers; run one now |
| `GET /queue`, `POST /queue/{kind}/{id}/retry` | Waiting and failed work; try it again |
| `GET /audit`, `/audit/verification` | Audit trail; check that nothing in it was changed |
| `GET /metrics/summary`, `/metrics/pipelines` | Live totals |
| `GET /monitoring`, `/monitoring/prometheus` | State of the service, for the console and for Prometheus |
| `GET /metrics/evaluation`, `POST /evaluation/run` | Simulation results |
| `POST /demo/...` | Simulate payments, orders, mandates, refunds, disputes and a card-testing attack (demo mode only) |

Every route needs a sign-in, except `/health`, `/health/ready`, the signed webhooks, the sign-in itself and the API docs (`/docs`).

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
  services/     safety gate, fraud check, actions, ledger, reconciliation, accounts, LLM
  db/           tables, encrypted columns, audit chain
  ml/           recovery scoring and the trained model
  evaluation/   recovery and fraud simulations, model training and benchmark, load test
  monitoring.py request ids, logs and request numbers
  domain/       statuses, state machine, currencies
frontend/src/   operator console
```
