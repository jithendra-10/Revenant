"""How many webhooks can the backend take, how fast, and does it stay correct?

Starts the real server with a new, empty database and simulated providers, then
sends signed Razorpay webhooks at a fixed rate. The rate does not slow down when
the server does, and an answer is timed from the moment its webhook was due, so
waiting is counted (a test that waits for each answer hides it). One webhook in
20 is sent twice. At the end the database must hold exactly one case for each
failed payment, and an unbroken audit log.

Run from backend/:
  python -m app.evaluation.load_test                      # SQLite
  python -m app.evaluation.load_test --rates 10,50        # webhooks per second
  python -m app.evaluation.load_test --database-url URL   # an EMPTY PostgreSQL database

The load comes from the same machine, so it takes some of the server's CPU.
Ends with exit code 1 if anything was lost, doubled or refused.
"""
import argparse
import asyncio
import json
import os
import platform
import random
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

SETTINGS = {
    "DEMO_MODE": "true",
    "LOG_JSON": "true",
    "LLM_API_KEY": "",
    "RESEND_API_KEY": "",
    "TTS_PROVIDER": "none",
    # Never quiet, so the result does not depend on the time of day.
    "QUIET_HOURS_START": "00:00",
    "QUIET_HOURS_END": "00:00",
}
REPEATED = 0.05
DRAIN_TIMEOUT = 180


def quantiles(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        f"p{q}_ms": round(ordered[min(len(ordered) * q // 100, len(ordered) - 1)] * 1000, 1) for q in (50, 95, 99)
    } | {"max_ms": round(ordered[-1] * 1000, 1)}


def make_webhooks(simulator, count: int, rng: random.Random) -> list:
    """Different customers and amounts, so the fraud check has nothing to stop."""
    from app.providers.simulated import SimulatedFailure

    reasons = ["otp_not_completed", "insufficient_balance", "gateway_error", "expired_card"]
    webhooks = []
    for _ in range(count):
        who = secrets.token_hex(6)
        webhooks.append(
            simulator.fail_payment(
                SimulatedFailure(rng.choice(reasons)),
                amount=rng.randint(20_000, 900_000),
                currency="INR",
                method="card",
                email=f"load.{who}@example.com",
                phone=f"+9190{rng.randrange(10**8):08d}",
                card=who,
            )
        )
    return webhooks


async def send_at_rate(url: str, webhooks: list, rate: float) -> tuple[list[float], list[int], float]:
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=200)
    async with httpx.AsyncClient(timeout=60, limits=limits) as http:
        await http.get(f"{url}/health")
        start = time.perf_counter() + 0.1

        async def send(number: int, webhook) -> tuple[float, int]:
            due = start + number / rate
            await asyncio.sleep(max(due - time.perf_counter(), 0))
            try:
                answer = await http.post(f"{url}/webhooks/razorpay", content=webhook.body, headers=webhook.headers)
                status = answer.status_code
            except httpx.HTTPError:
                status = 0
            return time.perf_counter() - due, status

        results = await asyncio.gather(*(send(i, w) for i, w in enumerate(webhooks)))
        took = time.perf_counter() - start
    return [r[0] for r in results], [r[1] for r in results], took


async def read_pages(url: str, path: str, *, readers: int = 5, seconds: float = 4) -> dict:
    """People looking at the console: each asks again as soon as it has the answer."""
    async with httpx.AsyncClient(timeout=60) as http:
        (await http.post(f"{url}/demo/login", json={"role": "viewer"})).raise_for_status()
        until, times = time.perf_counter() + seconds, []

        async def reader() -> None:
            while time.perf_counter() < until:
                start = time.perf_counter()
                (await http.get(url + path)).raise_for_status()
                times.append(time.perf_counter() - start)

        await asyncio.gather(*(reader() for _ in range(readers)))
    return {"path": path, "readers": readers, "per_second": round(len(times) / seconds, 1), **quantiles(times)}


def wait_until_done(engine) -> float:
    """Seconds until every webhook and every action that is due was handled."""
    from sqlalchemy import text

    start = time.perf_counter()
    open_work = text(
        "SELECT (SELECT count(*) FROM event_store WHERE status IN ('pending', 'running'))"
        " + (SELECT count(*) FROM action_records WHERE status = 'running'"
        " OR (status = 'pending' AND next_attempt_at IS NULL))"
    )
    while time.perf_counter() - start < DRAIN_TIMEOUT:
        with engine.connect() as db:
            if not db.execute(open_work).scalar():
                return time.perf_counter() - start
        time.sleep(0.2)
    raise SystemExit("The queued work was not finished in time")


def check_result(engine, expected: int) -> dict:
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from app.db import audit_chain

    def count(sql: str) -> int:
        return db.execute(text(sql)).scalar()

    with Session(engine) as db:
        found = {
            "different_webhooks_sent": expected,
            "webhooks_done": count("SELECT count(*) FROM event_store WHERE status = 'done'"),
            "cases": count("SELECT count(*) FROM recovery_cases"),
            "cases_with_a_link": count("SELECT count(*) FROM recovery_cases WHERE active_payment_link_id IS NOT NULL"),
            "actions_done_twice": count(
                "SELECT count(*) FROM (SELECT 1 FROM action_records WHERE status = 'done'"
                " GROUP BY case_id, action_type HAVING count(*) > 1) AS twice"
            ),
            "failed_work": count("SELECT count(*) FROM event_store WHERE status = 'failed'")
            + count("SELECT count(*) FROM action_records WHERE status = 'failed'"),
        }
        chain = audit_chain.verify(db)
        found |= {"audit_entries": chain.checked, "audit_log_intact": chain.intact}
    found["correct"] = (
        found["webhooks_done"] == found["cases"] == expected
        and not found["actions_done_twice"]
        and not found["failed_work"]
        and chain.intact
    )
    return found


def processing_seconds(engine, skip: int) -> list[float]:
    """From arrival to result, for the webhooks after the first `skip`."""
    from sqlalchemy import select

    from app.db.models import EventStore

    with engine.connect() as db:
        rows = db.execute(select(EventStore.received_at, EventStore.finished_at).order_by(EventStore.received_at)).all()
    return [(end - start).total_seconds() for start, end in rows[skip:]]


def run(rates: list[float], seconds: float, database_url: str | None, processes: int) -> dict:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        url = database_url or f"sqlite:///{Path(folder, 'load.db').as_posix()}"
        secret = secrets.token_hex(16)
        os.environ |= SETTINGS | {
            "DATABASE_URL": url, "DATA_KEY": secrets.token_urlsafe(32), "RAZORPAY_WEBHOOK_SECRET": secret,
        }  # fmt: skip
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, capture_output=True)

        # Only now, because these read the settings when they are imported.
        from sqlalchemy import text

        from app.db.session import engine
        from app.providers.simulated import SimulatedRazorpay

        with engine.connect() as db:
            if db.execute(text("SELECT count(*) FROM event_store")).scalar():
                raise SystemExit("The database is not empty")

        log_path = Path(folder, "server.log")
        with open(log_path, "w") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),
                 "--workers", str(processes), "--log-level", "warning"],
                stdout=log, stderr=log,
            )  # fmt: skip
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(100):
                try:
                    httpx.get(f"{base}/health/ready").raise_for_status()
                    break
                except httpx.HTTPError:
                    time.sleep(0.2)
            else:
                raise SystemExit("The server did not start:\n" + log_path.read_text()[-2000:])

            simulator, rng = SimulatedRazorpay(secret), random.Random(42)
            asyncio.run(send_at_rate(base, make_webhooks(simulator, 5, rng), 5))  # warm-up, not measured
            wait_until_done(engine)
            sent, steps = 5, []
            for rate in rates:
                new = make_webhooks(simulator, int(rate * seconds), rng)
                stream = list(new)
                for webhook in rng.sample(new, int(len(new) * REPEATED)):
                    stream.insert(rng.randint(stream.index(webhook) + 1, len(stream)), webhook)
                times, statuses, took = asyncio.run(send_at_rate(base, stream, rate))
                rest = wait_until_done(engine)
                work = quantiles(processing_seconds(engine, sent))
                sent += len(new)
                steps.append(
                    {
                        "sent_per_second": rate,
                        "webhooks": len(stream),
                        "answered_per_second": round(len(stream) / took, 1),
                        "not_ok": sum(s != 200 for s in statuses),
                        **quantiles(times),
                        "all_done_after_last_answer_s": round(rest, 1),
                        "arrival_to_result": work,
                    }
                )
            pages = [asyncio.run(read_pages(base, path)) for path in ("/cases", "/metrics/summary", "/monitoring")]
        finally:
            server.terminate()
            server.wait(20)
        report = {
            "machine": f"{platform.system()}, {os.cpu_count()} CPU threads, Python {platform.python_version()}",
            "database": engine.dialect.name,
            "server_processes": processes,
            "seconds_per_step": seconds,
            "webhooks": steps,
            "pages": pages,
            "result": check_result(engine, sent),
            "server_errors_in_log": log_path.read_text(errors="replace").count('"level": "ERROR"'),
        }
        engine.dispose()
    return report


def as_markdown(report: dict) -> str:
    lines = [
        f"**{report['database']}, {report['server_processes']} server process(es)**, {report['machine']},"
        f" {report['seconds_per_step']:g} s per step",
        "",
        "| Sent per second | Answered per second | Answer p50 | p95 | p99 | Arrival to result p95 | Refused |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in report["webhooks"]:
        lines.append(
            f"| {s['sent_per_second']:g} | {s['answered_per_second']} | {s['p50_ms']} ms | {s['p95_ms']} ms"
            f" | {s['p99_ms']} ms | {s['arrival_to_result']['p95_ms']} ms | {s['not_ok']} |"
        )
    lines += ["", "| Page, 5 readers | Per second | p50 | p95 |", "|---|---:|---:|---:|"]
    for p in report["pages"]:
        lines.append(f"| `{p['path']}` | {p['per_second']} | {p['p50_ms']} ms | {p['p95_ms']} ms |")
    result = report["result"]
    lines += [
        "",
        f"{result['different_webhooks_sent']} different webhooks, {result['cases']} cases,"
        f" {result['actions_done_twice']} actions done twice, {result['failed_work']} failed,"
        f" audit log of {result['audit_entries']} entries intact: {result['audit_log_intact']}",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rates", default="5,10,20")
    parser.add_argument("--seconds", type=float, default=8)
    parser.add_argument("--database-url")
    parser.add_argument("--processes", type=int, default=1)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args()
    outcome = run([float(r) for r in args.rates.split(",")], args.seconds, args.database_url, args.processes)
    print(as_markdown(outcome) if args.markdown else json.dumps(outcome, indent=2))
    if not outcome["result"]["correct"] or any(s["not_ok"] for s in outcome["webhooks"]):
        raise SystemExit("\nNot correct: " + json.dumps(outcome["result"]))
