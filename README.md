# Revenant

[![CI](https://github.com/jithendra-10/Revenant/actions/workflows/ci.yml/badge.svg)](https://github.com/jithendra-10/Revenant/actions/workflows/ci.yml)

**Revenant recovers failed payments safely.** When a payment fails, it finds the cause, picks the next step, checks that step against fixed safety and fraud rules, and books the money only after the provider confirms it.

**[Open the live demo](https://revenant-demo.onrender.com)** and choose a role. No account is needed, and all payments are simulated. After a quiet time it needs up to a minute to start.

![Overview: open cases, amounts at risk and recent activity](docs/images/overview.png)

## Why it is not simple
Sending a payment link is easy. Doing it with real money is not:

| Problem | What Revenant does |
|---|---|
| Providers send the same webhook twice, or the server stops halfway | Webhooks and actions are saved first and carry a key, so a repeat does nothing |
| A failed payment may be a stolen card | Fraud rules block the link, or ask a person |
| A recovered payment is refunded or disputed later | A double-entry ledger corrects the total |
| Large amounts need a second person | A separate approver role; nobody approves their own work |
| Somebody changes the records | Each audit entry is sealed to the one before, so changes are found |

**AI explains, rules decide, and people approve large amounts.** The language model only writes texts. Without it, recovery works the same.

## How it works

```mermaid
flowchart TD
    P["Razorpay, Stripe, PayPal"] -->|signed webhook| W["Check signature, save, answer"]
    W --> Q[("Queue in the database")]
    Q -->|payment failed| D["Find the cause, score the case"]
    Q -->|payment, refund or dispute| L[("Double-entry ledger, compared with the provider every day")]
    D --> G{"Safety and fraud rules"}
    G -->|allowed| A["Payment link, message or retry"]
    G -->|large or unclear| H["Approver decides"]
    G -->|blocked| X["Stop, or send to support"]
    H -->|approved| A
```

It handles three cases: **failed payments**, **abandoned checkouts** and **failed subscription charges**. Each provider is one adapter behind the same interface.

| | |
|---|---|
| ![A case blocked because the card is reported as stolen](docs/images/case.png) | ![Ledger with a refund and a dispute](docs/images/ledger.png) |
| Every decision shows which rules passed and which one stopped it | Refunds and disputes lower the recovered total |

## Results

| What | Result |
|---|---|
| Load test on PostgreSQL | 605 webhooks became exactly 605 cases; 95% answered in under 0.2 seconds at 40 per second |
| Simulated recovery, 500 cases | 56.4% recovered with 389 contacts and 0 rule violations. Contacting everyone: 56.6%, 500 and 158 |
| Fraud simulation | 96.5% of normal customers not affected. With Razorpay and Stripe, attacks reusing a card or email were left with no usable link |
| Tests | 403, including stopping the process at every database commit. CI also runs them on PostgreSQL |

**What this does not prove:** customers and recovery rates are simulated, and the adapters have not been tried on real provider accounts. Slow or careful fraud is not detected. The [report](REPORT.md) lists every limit, and how to [check each number yourself](REPORT.md#check-the-numbers-yourself).

## Run it

With Docker, then open http://localhost:10000:

```bash
docker build -t revenant-demo .
docker run -p 10000:10000 revenant-demo
```

**For development** you need Python 3.11 or 3.12 and Node 22. Create `backend/.env`:

```env
DATABASE_URL=sqlite:///./revenant.db
CORS_ORIGINS=http://localhost:5173
DEMO_MODE=true
DEMO_DATA=true
```

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:app --reload --port 8000
```

In a second terminal, then open http://localhost:5173:

```bash
cd frontend
npm install
npm run dev
```

Run the tests from `backend/` with `python -m pytest`. Settings for real use are under [Run it without demo mode](docs/DETAILS.md#run-it-without-demo-mode).

## Built with
**Backend:** Python, FastAPI, SQLAlchemy, PostgreSQL or SQLite, Celery, scikit-learn (training only)  
**Frontend:** React 19, TypeScript, Vite, Tailwind CSS  
**Checks:** GitHub Actions, pytest, Docker

## Read more
- [Details](docs/DETAILS.md): safety rules, fraud signs, security, providers, API routes
- [Report](REPORT.md): results, limits, tests and known issues
- [Plan](PLAN.md) and [progress](PROGRESS.md)
- [Demo](DEMO.md): how it is hosted, and a video script
