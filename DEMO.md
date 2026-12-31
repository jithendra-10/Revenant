# Revenant: Demo

The demo is online at **[revenant-demo.onrender.com](https://revenant-demo.onrender.com)**. This page says how it is hosted and has a script for a two-minute video.

## Put it online
One container serves the backend and the console. Payments are simulated, no keys are needed, and nothing is sent to anybody.

**On Render** (free plan):
1. Create an account at [render.com](https://render.com) and connect GitHub.
2. Choose **New > Blueprint** and this repository. It reads [`render.yaml`](render.yaml).
3. When it is running, open the address Render shows and try each role once.
4. Put the address at the top of the README.

A push to `main` updates it after CI passes, which also resets it.

A free service sleeps after 15 minutes without visitors and then needs about a minute to wake up. Open it before an interview. Each start makes 17 new sample cases: paid, waiting, refunded, disputed, for approval, and one blocked for fraud. They go through the real webhook code (`DEMO_DATA=true`, [`demo_data.py`](backend/app/demo_data.py)).

**Anywhere else that runs containers:**

```bash
docker build -t revenant-demo .
docker run -p 10000:10000 revenant-demo
```

Then open http://localhost:10000. Behind HTTPS, also set `COOKIE_SECURE=true`.

Every role can use **Simulate event**, also the viewer, because it plays the part of the customer.

**Keep in mind:** visitors share the same demo accounts and data, and there is no limit per visitor. Do not set real keys on it, or any visitor could make it send emails or use a paid AI service.

## Video script
About two minutes. Record the console at 1280 × 720 or larger.

| Time | Show | Say |
|---|---|---|
| 0:00 | Sign-in page, choose **Operator** | "Revenant follows up on failed payments. It works with Razorpay, Stripe and PayPal. Here the providers are simulated." |
| 0:10 | **Simulate event** > payment failure. The case opens | "A webhook arrives, its signature is checked, and the cause is found. The safety rules decide what may be done, and the customer gets one payment link." |
| 0:30 | Simulate the customer paying, then **Ledger** | "Only a confirmed payment counts as recovered. It is booked in a double-entry ledger." |
| 0:45 | **Simulate event** > high-value payment. Point at "Waiting for an approver" | "Large amounts need a second person. As an operator I cannot approve this." |
| 0:55 | Sign out, sign in as **Approver**, approve | "The approver can, and the audit log records who did it." |
| 1:10 | **Simulate event** > card testing | "Ten stolen cards in a row. A recovery link would help the thief, so it is blocked." |
| 1:25 | **Audit** > **Check for changes** | "Every entry is sealed to the one before. If somebody edits the database, this names the entry." |
| 1:35 | **Monitoring** | "Under load, webhooks are answered first and processed from a queue. The load test checks that none is lost or handled twice." |
| 1:50 | **Analytics** | "The recovery score is a trained model. The data is synthetic, and the report says what that does and does not prove." |
