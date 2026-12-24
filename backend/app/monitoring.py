"""What the service is doing: request ids, structured logs and request numbers.

Every request gets an id. It is in every log line and audit entry the request
causes, also in the work done after the answer, and in the X-Request-ID header.

The request numbers are kept in memory, for this process only. Everything about
queued work comes from the database (services/health.py), so it is right with
any number of processes.
"""
import json
import logging
import threading
import time
import uuid
from collections import Counter, deque
from contextvars import ContextVar
from datetime import datetime, timezone

from app.redact import redact

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

logger = logging.getLogger("app.requests")

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
_MINUTES = 60


# --- logs ----------------------------------------------------------------------


class JsonFormatter(logging.Formatter):
    """One JSON object per line, which log tools can search by field."""

    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id.get(),
            **getattr(record, "fields", {}),
        }
        if record.exc_text or record.exc_info:
            line["error"] = record.exc_text or self.formatException(record.exc_info)
        return json.dumps(line, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        record.request_id = request_id.get() or "-"
        return super().format(record)


def configure_logging(*, as_json: bool) -> None:
    """Redaction (app/redact.py) happens earlier, when a record is made."""
    root = logging.getLogger()
    handler = next((h for h in root.handlers if h.get_name() == "revenant"), None)
    if handler is None:
        handler = logging.StreamHandler()
        handler.set_name("revenant")
        root.addHandler(handler)
    handler.setFormatter(JsonFormatter() if as_json else TextFormatter())
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per provider call otherwise
    logging.getLogger("uvicorn.access").disabled = True  # RequestMonitor writes that line
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True


# --- numbers -------------------------------------------------------------------


class RequestStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.started_at = time.time()
            self.statuses: Counter = Counter()  # (method, route, status) -> requests
            self.durations: dict[tuple[str, str], list[int]] = {}  # requests per bucket, the last is "slower"
            self.seconds: Counter = Counter()
            self.minutes: deque = deque(maxlen=_MINUTES)  # [minute, requests, errors]

    def add(self, method: str, route: str, status: int, seconds: float) -> None:
        method = method if method in _METHODS else "OTHER"
        bucket = next((i for i, limit in enumerate(BUCKETS) if seconds <= limit), len(BUCKETS))
        minute = int(time.time() // 60)
        with self._lock:
            self.statuses[method, route, status] += 1
            self.durations.setdefault((method, route), [0] * (len(BUCKETS) + 1))[bucket] += 1
            self.seconds[method, route] += seconds
            if not self.minutes or self.minutes[-1][0] != minute:
                self.minutes.append([minute, 0, 0])
            self.minutes[-1][1] += 1
            self.minutes[-1][2] += status >= 500

    def snapshot(self) -> dict:
        with self._lock:
            statuses, seconds = Counter(self.statuses), Counter(self.seconds)
            durations = {key: list(counts) for key, counts in self.durations.items()}
            minutes = {m: (requests, errors) for m, requests, errors in self.minutes}
        now = int(time.time() // 60)
        routes = []
        for (method, route), counts in durations.items():
            by_status = {s: n for (m, r, s), n in statuses.items() if (m, r) == (method, route)}
            routes.append(
                {
                    "method": method,
                    "route": route,
                    "requests": sum(counts),
                    "client_errors": sum(n for s, n in by_status.items() if 400 <= s < 500),
                    "server_errors": sum(n for s, n in by_status.items() if s >= 500),
                    "p50_ms": quantile_ms(counts, 0.5),
                    "p95_ms": quantile_ms(counts, 0.95),
                }
            )
        return {
            "started_at": datetime.fromtimestamp(self.started_at, timezone.utc).isoformat(),
            "routes": sorted(routes, key=lambda r: -r["requests"]),
            "per_minute": [
                {
                    "at": datetime.fromtimestamp(m * 60, timezone.utc).isoformat(),
                    "requests": minutes.get(m, (0, 0))[0],
                    "errors": minutes.get(m, (0, 0))[1],
                }
                for m in range(max(now - _MINUTES + 1, int(self.started_at // 60)), now + 1)
            ],
            "raw": {"statuses": statuses, "durations": durations, "seconds": seconds},
        }


def quantile_ms(counts: list[int], q: float) -> float | None:
    """An estimate from the buckets, the way Prometheus does it."""
    total = sum(counts)
    if not total:
        return None
    rank, seen, low = q * total, 0, 0.0
    for limit, count in zip(BUCKETS, counts):
        if count and seen + count >= rank:
            return round((low + (limit - low) * (rank - seen) / count) * 1000, 1)
        seen, low = seen + count, limit
    return BUCKETS[-1] * 1000  # slower than the last bucket


stats = RequestStats()


# --- in front of every request ---------------------------------------------------


class RequestMonitor:
    """Plain ASGI, so it can time the answer without the work queued behind it."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Never taken from the caller: it ends up in the audit log.
        current = uuid.uuid4().hex
        token = request_id.set(current)
        start, status, done = time.perf_counter(), 500, False

        def record() -> None:
            nonlocal done
            done = True
            seconds = time.perf_counter() - start
            route = getattr(scope.get("route"), "path", None) or "other"
            stats.add(scope["method"], route, status, seconds)
            path = redact(scope["path"][:200])
            fields = {
                "method": scope["method"],
                "route": route,
                "path": path,  # without the query, which may hold anything
                "status": status,
                "duration_ms": round(seconds * 1000, 1),
            }
            logger.info("%s %s %s", scope["method"], path, status, extra={"fields": fields})

        async def send_and_record(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", ()), (b"x-request-id", current.encode())]}
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                record()

        try:
            await self.app(scope, receive, send_and_record)
        except Exception:
            if not done:
                status = 500
                record()
            raise
        finally:
            request_id.reset(token)
