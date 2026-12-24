"""Celery app entrypoint + scheduled tasks.

Run with `celery -A app.worker.celery_app worker -B` (the `-B` embeds the
beat scheduler in the same process, which is fine at this scale).

The work itself is queued in the database, not in Redis, so nothing is lost
if Redis is emptied. Redis only tells the worker when to look.

In demo mode the tasks do nothing: the simulated providers live in the API
process, which then does this work itself (see services/maintenance.py).
"""
from celery import Celery
from celery.signals import setup_logging

from app.config import get_settings
from app.db.session import SessionLocal
from app.monitoring import configure_logging
from app.redact import install_log_redaction
from app.services import maintenance

settings = get_settings()
install_log_redaction()


@setup_logging.connect
def _use_our_logs(**_):  # otherwise Celery sets up its own
    configure_logging(as_json=settings.logs_json)


celery_app = Celery("revenant", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.task_default_queue = "revenant"
celery_app.conf.beat_schedule = {
    "drain-queues": {"task": "app.worker.drain_queues_task", "schedule": 15.0},
    "scan-and-close": {"task": "app.worker.scan_and_close_task", "schedule": float(maintenance.SCAN_SECONDS)},
    "reconcile": {"task": "app.worker.reconcile_task", "schedule": 3600.0},  # only runs if a day has passed
}


def _run(task):
    if settings.demo_mode:
        return None
    with SessionLocal() as db:
        return task(db)


@celery_app.task(name="app.worker.drain_queues_task")
def drain_queues_task():
    return _run(maintenance.drain_queues)


@celery_app.task(name="app.worker.scan_and_close_task")
def scan_and_close_task():
    return _run(maintenance.scan_and_close)


@celery_app.task(name="app.worker.reconcile_task")
def reconcile_task():
    return _run(maintenance.reconcile_if_due)
