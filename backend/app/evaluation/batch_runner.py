"""Batch evaluation entrypoint (spec sections 20.13, 30, FR-17)."""
from app.config import Settings, get_settings
from app.evaluation.dataset import generate_dataset
from app.evaluation.metrics import build_report


def run_batch(*, seed: int = 42, batch_size: int = 500, settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    cases = generate_dataset(seed=seed, size=batch_size)
    return build_report(cases, seed=seed, settings=settings)
