"""Is it running, is it ready, and how is it doing?"""
import hmac

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.common import api_error
from app.config import get_settings
from app.db.session import get_db
from app.monitoring import BUCKETS, stats
from app.services import health as state

router = APIRouter(tags=["health"])
signed_in_router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict:
    """The process answers."""
    return {"status": "ok"}


@router.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    """It can do its work: the database answers."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "database unavailable"})
    return {"status": "ok"}


@signed_in_router.get("/monitoring")
def monitoring(db: Session = Depends(get_db)):
    """For the Monitoring screen."""
    requests = stats.snapshot()
    del requests["raw"]
    return {"data": {"requests": requests, **state.queue_state(db)}}


@router.get("/monitoring/prometheus", response_class=PlainTextResponse)
def prometheus(request: Request, db: Session = Depends(get_db)):
    """For a Prometheus server, which signs in with METRICS_TOKEN."""
    token = get_settings().metrics_token
    given = request.headers.get("authorization", "")
    if not token or not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
        raise api_error(401, "NOT_SIGNED_IN", "This needs the metrics token")
    return "\n".join(_lines(db)) + "\n"


def _label(value: object) -> str:
    return str(value).replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def _sample(name: str, value: object, **labels: object) -> str:
    inside = ",".join(f'{key}="{_label(v)}"' for key, v in labels.items())
    return f"{name}{{{inside}}} {value}" if inside else f"{name} {value}"


def _lines(db: Session):
    raw = stats.snapshot()["raw"]
    yield "# HELP revenant_http_requests_total Requests answered by this process."
    yield "# TYPE revenant_http_requests_total counter"
    for (method, route, status), count in raw["statuses"].items():
        yield _sample("revenant_http_requests_total", count, method=method, route=route, status=status)

    name = "revenant_http_request_duration_seconds"
    yield f"# HELP {name} Time until the answer was sent."
    yield f"# TYPE {name} histogram"
    for (method, route), counts in raw["durations"].items():
        total = 0
        for limit, count in zip((*BUCKETS, "+Inf"), counts):
            total += count
            yield _sample(f"{name}_bucket", total, method=method, route=route, le=limit)
        yield _sample(f"{name}_sum", round(raw["seconds"][method, route], 6), method=method, route=route)
        yield _sample(f"{name}_count", total, method=method, route=route)

    work = state.queue_state(db)
    yield "# HELP revenant_queue_items Unfinished work in the database."
    yield "# TYPE revenant_queue_items gauge"
    for queue, values in work["queues"].items():
        for status in ("pending", "running", "failed"):
            yield _sample("revenant_queue_items", values[status], queue=queue, status=status)
    yield "# HELP revenant_queue_oldest_due_seconds How long the oldest work that could start has waited."
    yield "# TYPE revenant_queue_oldest_due_seconds gauge"
    for queue, values in work["queues"].items():
        yield _sample("revenant_queue_oldest_due_seconds", values["oldest_due_seconds"], queue=queue)

    yield "# HELP revenant_cases Recovery cases."
    yield "# TYPE revenant_cases gauge"
    for status, count in state.cases_by_status(db).items():
        yield _sample("revenant_cases", count, status=status)
