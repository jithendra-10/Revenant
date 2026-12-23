"""FastAPI application entrypoint."""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app.api import approvals, audit, cases, decisions, demo, evaluation, health, ledger, metrics, work
from app.api import settings as settings_api
from app.config import get_settings
from app.domain.state_machine import IllegalTransitionError
from app.ingestion import webhook_router
from app.providers.base import ProviderError
from app.providers.registry import UnknownProviderError
from app.services.maintenance import BackgroundWorker

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    worker = BackgroundWorker() if settings.runs_worker_in_app else None
    if worker:
        worker.start()
    yield
    if worker:
        worker.stop()


app = FastAPI(title="Revenant", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(IllegalTransitionError)
def illegal_transition_handler(_: Request, exc: IllegalTransitionError) -> JSONResponse:
    """The case is in a state that does not allow the request: a conflict,
    not a server fault. Applies to every route."""
    return JSONResponse(
        status_code=409, content={"detail": {"error": {"code": "ILLEGAL_TRANSITION", "message": str(exc)}}}
    )


@app.exception_handler(StaleDataError)
@app.exception_handler(IntegrityError)
def conflict_handler(_: Request, exc: Exception) -> JSONResponse:
    """Someone else changed the same case a moment earlier. Nothing was saved."""
    message = "The case was changed at the same moment. Load it again and retry."
    return JSONResponse(status_code=409, content={"detail": {"error": {"code": "CONFLICT", "message": message}}})


@app.exception_handler(UnknownProviderError)
def unknown_provider_handler(_: Request, exc: UnknownProviderError) -> JSONResponse:
    return JSONResponse(
        status_code=404, content={"detail": {"error": {"code": "UNKNOWN_PROVIDER", "message": str(exc)}}}
    )


@app.exception_handler(ProviderError)
def provider_error_handler(_: Request, exc: ProviderError) -> JSONResponse:
    """The payment provider failed, not this service. Webhook senders retry."""
    return JSONResponse(
        status_code=502, content={"detail": {"error": {"code": "PROVIDER_ERROR", "message": str(exc)}}}
    )


app.include_router(health.router)
app.include_router(webhook_router.router)
app.include_router(cases.router)
app.include_router(decisions.router)
app.include_router(ledger.router)
app.include_router(work.router)
app.include_router(audit.router)
app.include_router(demo.router)
app.include_router(approvals.router)
app.include_router(settings_api.router)
app.include_router(metrics.router)
app.include_router(evaluation.router)
