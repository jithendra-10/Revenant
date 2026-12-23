"""Celery app entrypoint + scheduled tasks.

Run with `celery -A app.worker.celery_app worker -B` (the `-B` embeds the
beat scheduler in the same process, which is fine at this scale -- a
dedicated beat container is a P2 concern).
"""
from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery("revenant", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.task_default_queue = "revenant"
celery_app.conf.beat_schedule = {
    "scan-checkout-abandonment": {
        "task": "app.worker.scan_checkout_abandonment_task",
        "schedule": 900.0,  # every 15 minutes, per spec section 7.3
    },
}


@celery_app.task(name="app.worker.scan_checkout_abandonment_task")
def scan_checkout_abandonment_task() -> dict:
    from app.db.session import SessionLocal
    from app.pipelines import checkout_abandonment

    db = SessionLocal()
    try:
        result = checkout_abandonment.run_scan_and_expire(db)
        db.commit()
        return result
    finally:
        db.close()
