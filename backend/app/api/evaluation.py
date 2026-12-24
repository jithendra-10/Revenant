"""Batch evaluation API (spec section 13.4 / FR-17)."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.security import may_operate
from app.config import Settings, get_settings
from app.db.models import EvaluationRun
from app.db.session import get_db
from app.evaluation.batch_runner import run_batch

router = APIRouter(prefix="/evaluation", tags=["evaluation"])


class RunEvaluationRequest(BaseModel):
    seed: int = 42
    batch_size: int = Field(500, ge=1, le=5000)  # it runs while the caller waits


@router.post("/run", dependencies=[Depends(may_operate)])
def run_evaluation(
    body: RunEvaluationRequest, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
):
    report = run_batch(seed=body.seed, batch_size=body.batch_size, settings=settings)

    run = EvaluationRun(seed=body.seed, batch_size=body.batch_size, report=report)
    db.add(run)
    db.commit()

    return {"data": {"run_id": run.id, "report": report}}


@router.get("/{run_id}/report")
def get_evaluation_report(run_id: str, db: Session = Depends(get_db)):
    run = db.get(EvaluationRun, run_id)
    if not run:
        raise HTTPException(
            status_code=404, detail={"error": {"code": "RUN_NOT_FOUND", "message": f"No evaluation run {run_id}"}}
        )
    return {
        "data": {
            "run_id": run.id,
            "seed": run.seed,
            "batch_size": run.batch_size,
            "created_at": run.created_at.isoformat(),
            "report": run.report,
        }
    }
