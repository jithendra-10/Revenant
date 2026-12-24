"""FastAPI application entrypoint."""
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from app import crypto
from app.api import approvals, audit, auth, cases, decisions, demo, evaluation, health, ledger, metrics, users, work
from app.api import settings as settings_api
from app.api.security import current_user
from app.config import get_settings
from app.domain.state_machine import IllegalTransitionError
from app.ingestion import webhook_router
from app.monitoring import RequestMonitor, configure_logging
from app.providers.base import ProviderError
from app.providers.registry import UnknownProviderError
from app.redact import install_log_redaction
from app.services.maintenance import BackgroundWorker

settings = get_settings()
install_log_redaction()
configure_logging(as_json=settings.logs_json)


@asynccontextmanager
async def lifespan(_: FastAPI):
    crypto.master_key()  # stop here if it is missing, not at the first payment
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
app.add_middleware(RequestMonitor)  # added last, so it is around everything else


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


# Open to anyone: providers sign their webhooks, and these check the user themselves.
for open_router in (health.router, webhook_router.router, auth.router):
    app.include_router(open_router)

for router in (
    cases.router,
    decisions.router,
    ledger.router,
    work.router,
    audit.router,
    demo.router,
    approvals.router,
    settings_api.router,
    metrics.router,
    evaluation.router,
    users.router,
    health.signed_in_router,
):
    app.include_router(router, dependencies=[Depends(current_user)])

if settings.console_dir:  # last, because it answers every path that is left
    app.mount("/", StaticFiles(directory=settings.console_dir, html=True), name="console")
