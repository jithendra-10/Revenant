# Revenant: Report

What was checked, what was found and what the numbers are. Last updated 2026-12-24.

## Summary
The backend design is sound: fixed rules decide, the LLM only explains, and people approve large amounts. The same recovery flow now works for Razorpay, Stripe and PayPal, and all tests pass. Crashes and repeated events no longer lose or double an action, and refunds and disputes are booked. Common card-testing attacks are blocked, though careful attackers still get through. Approving needs the right role, and changes to the audit log are found. The recovery score now comes from a trained model that predicts better than the old formula, on synthetic data. A load test shows that no webhook is lost when more arrive than can be processed. It is still a demo: payments are simulated.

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

**Recovery score quality** on these 500 cases: precision 0.61, recall 0.82, F1 0.70, Brier score 0.219. The hand-set weights had a Brier score of 0.241, and always predicting 50% gives 0.25.

Run it from `backend/`:

```bash
python -c "from app.evaluation.batch_runner import run_batch; import json; print(json.dumps(run_batch(seed=42, batch_size=500), indent=2))"
```

## Recovery model
**Goal of Phase 6:** the model beats the hand-set weights on unseen data, or the weights stay. **It does, and it is now used for failed payments.** All data is synthetic.

Two rules were fixed before the test data was used. The model must predict better, with the whole 95% interval on the good side, and Revenant must recover no less money with it.

| 16,948 unseen cases | Brier score | Calibration error | AUC |
|---|---:|---:|---:|
| Hand-set weights | 0.2408 | 0.060 | 0.625 |
| Average per failure reason | 0.2209 | 0.009 | 0.674 |
| **Logistic regression** (used) | **0.2211** | **0.007** | **0.673** |
| Gradient boosting | 0.2214 | 0.011 | 0.669 |

The Brier score fell by 0.018 to 0.022 (95% interval). Calibration error is the average gap between predicted and real recovery: 6 points before, 0.7 now.

| Revenant on 20,000 unseen cases | Recovery rate | Contacts | Net recovered |
|---|---:|---:|---:|
| Hand-set weights, minimum score 0.40 | 56.4% | 15,417 | ₹7.74 crore |
| **Model, minimum score 0.25** | **56.4%** | **15,417** | **₹7.74 crore** |
| Model, minimum score 0.40 | 53.0% | 10,574 | ₹7.28 crore |

**What it shows**
- **Better predictions, same money.** Contacting a customer costs about ₹12 here, so it pays to contact nearly everyone who may be contacted, and both scores do. The model makes the score on the screen believable. It does not earn more.
- **The minimum score had to change with the model.** Honest scores are lower: about 27% for a customer with too little money. The old minimum would have dropped them. The new one was chosen on separate tuning data.
- **Machine learning is not what helped.** Looking at the failure reason is. A plain average per reason does as well as the model.
- **If the assumed rates are wrong,** the model still beats the hand-set weights in 96% of 1,000 random worlds with moderately different rates, and in 80% with very different ones.

**Limits**
- The training and test cases come from the same simulator, whose recovery rates are assumptions. The result shows that the model learned them, **not that it works on real customers.** It must be trained again on real outcomes before real use.
- In the simulator only the failure reason matters. Payment method, time of day and customer history are not used, because the simulator says nothing about them.
- The score is the chance of recovery *with* help. It does not say how much the help adds, which needs an experiment with real customers.
- Checkouts and subscriptions still use hand-set weights, because the simulator does not produce such cases.

Run it from `backend/`: `pip install -r requirements-ml.txt`, then `python -m app.evaluation.recovery_training`. Add `--save` to store the model.

## Fraud check
### Attacks stopped, and customers held up
Simulated traffic over 7 days through the real webhook code, seed 42: 400 normal customers with a failed payment, 1,200 normal payments that worked, and 25 attacks. Without the check, every attempt below would get a link.

| Attack (5 of each) | Attempts | Links sent at first | Links still open after the attack |
|---|---:|---:|---:|
| 20 cards in 20 minutes, one email | 100 | 10 | **0** |
| One card, 15 emails in an hour | 75 | 10 | **0** (PayPal: 75) |
| New card and email each time, one amount | 150 | 44 | 44 |
| New card and email each time, random amounts | 150 | 150 | **150: not detected** |
| 6 cards with one email, one every 13 hours | 30 | 30 | **30: not detected** |

| Normal customers | Razorpay and Stripe | PayPal |
|---|---:|---:|
| Not affected | 386 (96.5%) | 388 (97.0%) |
| Waited for a person | 13 (3.3%) | 12 (3.0%) |
| Wrongly blocked | 1 (0.3%) | 0 |

The table shows Razorpay and Stripe, which gave the same result. PayPal differs in two places: it does not say which card was used, so one card with many emails is not seen there, and 20 links instead of 10 go out before the first attack is noticed.

**Limits**
- The behaviour of customers and attackers is assumed. The rates show how the rules react to it, not what a real shop would see.
- An attacker who changes everything each time, or goes slowly, is not caught. Providers send no IP address or device in their webhooks, which is what would link such attempts. Stripe Radar and similar tools see that data and are still needed.
- The simulation runs one provider at a time and events in order.

Run it from `backend/` with `razorpay`, `stripe` or `paypal`: `python -m app.evaluation.fraud_simulation stripe`

### Would a trained model do better?
Offline benchmark on [real European card payments from 2013](https://www.openml.org/d/1597): 283,726 after removing exact copies, 473 of them fraud (0.17%). Models learn from the first 60% by time, thresholds are set on the next 20%, and the table is the last 20%: 56,746 payments, 74 fraud.

| | PR-AUC (95% interval) | Precision | Recall | False alarms | Their cost | Total cost |
|---|---:|---:|---:|---:|---:|---:|
| No check | | | 0% | 0 | €0 | €7,728 |
| Rule: large amounts | 0.001 (0.001 to 0.003) | 0.4% | 1.4% | 275 | €1,375 | €7,603 |
| Logistic regression | 0.747 (0.624 to 0.846) | 94.2% | 66.2% | 3 | €15 | €3,597 |
| Random forest | 0.791 (0.703 to 0.874) | 44.7% | 79.7% | 73 | €365 | €3,085 |
| **Gradient boosting** (chosen) | 0.773 (0.671 to 0.859) | 86.7% | 70.3% | 8 | €40 | €4,223 |

Total cost is the fraud let through plus €5 for each payment a person reviews. The €5 is an assumption.

**What it shows**
- Every model is far better than looking at the amount alone.
- The three models cannot be told apart: their intervals overlap. With 74 frauds, a few expensive ones decide the cost.
- Gradient boosting was chosen before looking at the test part, because it scored best on the tuning part. It then had the highest cost of the three. The choice was not changed afterwards, because that would make the result look better than it is.

**Limits**
- **The model is not used live.** Its inputs are anonymised columns that webhooks do not contain.
- The data has no customer or card ID, so only the amount rule can be compared, in a simplified form. This does not show that a model beats our other rules.

Run it from `backend/`: `pip install -r requirements-ml.txt`, download [creditcard.arff](https://www.openml.org/data/v1/download/1673544/creditcard.arff) (151 MB), then `python -m app.evaluation.fraud_benchmark creditcard.arff`. Source: Dal Pozzolo et al., *Calibrating Probability with Undersampling for Unbalanced Classification*, IEEE CIDM 2015.

## Load test
The real server, a new database, and signed Razorpay webhooks sent at a fixed rate for 8 seconds per step. The time counts from the moment a webhook was due, so waiting is included. One in 20 is sent twice.

**SQLite, one process, laptop** (Windows, 12 CPU threads, Python 3.12):

| Sent per second | Answered per second | Answer p50 | p95 | p99 | Arrival to result p95 | Refused |
|---:|---:|---:|---:|---:|---:|---:|
| 5 | 5.1 | 30 ms | 40 ms | 41 ms | 0.06 s | 0 |
| 10 | 10.1 | 50 ms | 468 ms | 1.4 s | 3.1 s | 0 |
| 20 | 20.0 | 44 ms | 231 ms | 668 ms | 14.9 s | 0 |

285 different webhooks became 285 cases. No action was done twice, no work failed, and the audit log of 4,535 entries was intact.

**PostgreSQL 15, in CI** (GitHub runner, 2 CPU threads shared by the server, the database and the load, Python 3.11):

| Processes | Sent per second | Answered per second | Answer p50 | p95 | p99 | Arrival to result p95 | Refused |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 5 | 5.1 | 12 ms | 15 ms | 21 ms | 0.05 s | 0 |
| 1 | 10 | 10.1 | 17 ms | 21 ms | 26 ms | 0.06 s | 0 |
| 1 | 20 | 19.9 | 58 ms | 96 ms | 110 ms | 5.7 s | 0 |
| 1 | 40 | 39.8 | 84 ms | 140 ms | 173 ms | 19.4 s | 0 |
| 3 | 5 | 5.1 | 11 ms | 15 ms | 39 ms | 0.07 s | 0 |
| 3 | 10 | 10.1 | 17 ms | 54 ms | 74 ms | 0.12 s | 0 |
| 3 | 20 | 19.7 | 110 ms | 195 ms | 233 ms | 3.8 s | 0 |
| 3 | 40 | 38.7 | 251 ms | 366 ms | 410 ms | 16.4 s | 0 |

In each run, 605 different webhooks became 605 cases. No action was done twice, no work failed, and the audit log was intact. Source: [CI run](https://github.com/jithendra-10/Revenant/actions/runs/51627744091).

**What it shows**
- **PostgreSQL with one process** keeps up with 10 webhooks per second and begins to fall behind at 20.
- **Three processes were not faster** on this machine. With 2 CPU threads they only compete with each other. The run does show that several processes together lose and double nothing.
- **SQLite: roughly 10 webhooks per second, or a little less,** is what one process fully handles on the laptop. Above that, answers stay fast and the backlog waits in the database.
- **Before the fix this phase made,** a run with 5 seconds per step at 20 per second gave a p95 of 19 seconds and only 3.3 answers per second. Every webhook was processed at once, up to 40 at a time, and they competed with the answers. SQLite also wrote to the disk several times per commit.
- **Safety costs speed.** One webhook takes about 11 commits and 120 queries, because each step is saved before the next one starts.
- **Pages:** with 285 cases and 5 people asking without a pause, the case list takes 0.44 s (p50) and the summary 0.12 s.

**Limits**
- The load comes from the same machine and takes some of its CPU. Runs differ, so read the numbers as a size, not as exact values.
- The simulated providers answer at once. Real ones need time for each call.
- 8 seconds per step does not show what happens after hours.
- CI machines differ too. In three runs with one process at 40 per second, the p95 of the answers was between 67 and 140 ms.
- The two tables come from different machines, so they do not compare SQLite with PostgreSQL.

Run it from `backend/`: `python -m app.evaluation.load_test`. It takes about a minute and fails if anything is lost, doubled or refused.

## Check the numbers yourself
From `backend/`, after installing the requirements. None of these needs a key.

| Number | Command |
|---|---|
| 403 tests | `python -m pytest` |
| Recovery rate 56.4%, 389 contacts, 0 violations | The command under [Simulation results](#simulation-results), or **Analytics** in the console |
| 96.5% of normal customers not affected by the fraud check | `python -m app.evaluation.fraud_simulation stripe` |
| Load test | `python -m app.evaluation.load_test` |
| Recovery model: Brier score 0.221 against 0.241 | `python -m app.evaluation.recovery_training` (needs `requirements-ml.txt`) |
| Fraud model benchmark | See [below the table](#would-a-trained-model-do-better) (needs a 151 MB download) |

The [CI runs](https://github.com/jithendra-10/Revenant/actions) show the tests and the load test without installing anything.

## Security
**Goal of Phase 5:** an unauthorised user cannot approve anything, and editing an old audit row is detected.

| Goal | How it is tested | Result |
|---|---|---|
| Nothing is open by accident | Every route is called without a sign-in | 401, except 7 listed routes |
| Each role does only its own work | Every restricted route is called with every role | 403 unless the role allows it |
| Only an approver approves | The other three roles try, on both approval routes | Refused, case unchanged, attempt recorded |
| A changed audit log is found | Edit, delete, renumber or insert rows directly in the database; put in a new hash without the key | First bad entry named |
| Parallel work keeps one chain | 6 writers at once, 60 entries | Intact, no gaps |
| No readable customer data | Every column of every table is searched after a recovery, with each provider | Nothing found |

**Limits**
- The audit chain alone does not show that the *newest* entries were cut off, or that an old backup was put back. `verify-audit` prints a checkpoint for that; somebody has to keep it outside the database and pass it in next time.
- Anyone with both the database and `DATA_KEY` can read everything and rebuild the chain. The key is an environment variable, not in a key management service.
- Entries from before migration `0006` were sealed as they were then. Earlier changes to them cannot be seen.
- An admin cannot approve, but could create an approver account for themselves. That is recorded, not prevented.
- Removing emails and phone numbers from logs works by pattern. Names and addresses in free text are not recognised.
- There is no second factor, single sign-on or limit per IP address. Somebody who knows a username can keep that account locked with wrong passwords.

## Tests
403 pass and 0 fail on SQLite, locally (Python 3.12). CI has not run the 6 newest yet; it passed 397 on SQLite (Python 3.11) and 393 of them on PostgreSQL. It also builds and starts the demo container; the other 4 test the migrations. CI runs the migrations on PostgreSQL separately, but on an empty database: converting existing data in `0006` is tested on SQLite only.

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
- Phase 4: a card-testing attack, its reasons and history, and the approval window for a medium risk
- Phase 8: the sample cases on the Overview, cases, approvals, ledger, case and Monitoring screens
- Phase 7: the Monitoring screen, and the console served by the backend itself. Also every screen of the live demo on Render, with no errors
- Phase 6: the Analytics and Settings screens
- Phase 5: sign-in and sign-out as operator, approver and admin, an approval refused and one given, the accounts list, and the audit check before and after a row was edited in the database

**Not checked yet**
- Docker Compose and the Celery worker
- The running app on PostgreSQL (its tests pass there)
- Real Razorpay, Stripe and PayPal servers. The adapters and the simulated servers were both written from the provider docs, so a misread doc would be wrong in both and the tests would not show it.
- Real email, voice and LLM calls. The email service is now called directly with a key against repeats; that request has not been tried on a real account.

## Open issues

| # | Severity | Issue | Phase |
|---|---|---|---|
| 30 | Medium | `DATA_KEY` cannot be replaced: after a leak, old data would have to be re-encrypted by hand | None planned |
| 31 | Medium | Original webhooks are kept for ever, encrypted. There is no deletion period and no way to erase one customer | None planned |
| 32 | Medium | No second factor, single sign-on or limit per IP address | None planned |
| 33 | Medium | The recovery model is trained on synthetic data only. Real outcomes are stored, but nothing trains on them yet | None planned; needs real customers |
| 25 | Medium | Reconciliation reports differences, but correcting them means sending the event again from the provider's dashboard | None planned |
| 28 | Medium | Slow attacks, and attacks with a new card and email each time, are not detected | None planned; needs IP or device data |
| 29 | Low | With PayPal, one card used by many customers is not detected | None planned |
| 26 | Low | Reconciliation knows only our own cases. It does not read bank payouts or provider fees | None planned |
| 27 | Low | PayPal does not say how much of a partly refunded payment was refunded, so those payments cannot be fully checked | None planned |
| 34 | Medium | The public demo has no limit per visitor, and visitors share accounts and data. A restart resets it | None planned |
| 35 | Low | Request numbers on the Monitoring screen are for one process and start again with it | None planned |
| 24 | Low | Rupee rates are fixed settings, not live rates | None planned |
| 18 | Low | The UI has no React type definitions, so the type check misses some mistakes | 7 |
| 19 | Low | `frontend/bun.lock` is out of date; the project uses npm | 7 |

## Fixed
| Date | Issue |
|---|---|
| 2026-12-31 | The public demo opened with no cases |
| 2026-12-24 | An LLM key was in the code and git history (#1). The project owner deleted it at the provider, and this history no longer contains it |
| 2026-12-24 | One test failed when it ran at night in India |
| 2026-12-24 | Under load, webhooks were answered after many seconds, late enough for a provider to send them again |
| 2026-12-24 | In a demo, an admin could switch off a role for every other visitor |
| 2026-12-24 | The recovery score ignored why the payment failed and was barely better than a coin flip |
| 2026-12-23 | No login: anyone who could reach the API could approve cases (#3) |
| 2026-12-23 | The audit log recorded whatever name the client sent |
| 2026-12-23 | Emails and phone numbers were stored readably, also in the original webhooks |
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
