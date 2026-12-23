"""FastAPI application entrypoint."""
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import approvals, audit, cases, decisions, demo, evaluation, health, ledger, metrics, settings as settings_api
from app.config import get_settings
from app.domain.state_machine import IllegalTransitionError
from app.ingestion import webhook_router

settings = get_settings()

app = FastAPI(title="Revenant", version="1.0.0")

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


app.include_router(health.router)
app.include_router(webhook_router.router)
app.include_router(cases.router)
app.include_router(decisions.router)
app.include_router(ledger.router)
app.include_router(audit.router)
app.include_router(demo.router)
app.include_router(approvals.router)
app.include_router(settings_api.router)
app.include_router(metrics.router)
app.include_router(evaluation.router)
