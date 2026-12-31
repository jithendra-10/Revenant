"""Work that no webhook starts: retrying what is queued, looking for abandoned
orders, closing old cases and the daily reconciliation.

It runs in the Celery worker, or in a thread of the API process when there is
no Celery (always in demo mode). Several can run at once without harm.
"""
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import RecoveryCase, ReconciliationRun, utcnow
from app.db.repositories import list_scannable_orders, transition_case
from app.db.session import SessionLocal
from app.domain.enums import CaseStatus, PipelineType
from app.services import actions, recheck, reconciliation

logger = logging.getLogger(__name__)

QUEUE_SECONDS = 5
SCAN_SECONDS = 900
RECONCILE_EVERY = timedelta(hours=24)
# In these stages nobody is working on the case, so it may simply run out.
_CAN_RUN_OUT = (CaseStatus.ACTION_PROPOSED, CaseStatus.ACTION_EXECUTED, CaseStatus.PAYMENT_PENDING)


def drain_queues(db: Session) -> dict:
    from app.ingestion import events  # deferred: avoid import cycle

    return {"events": events.process_due_events(db), "actions": actions.run_due_actions(db)}


def scan_and_close(
    db: Session, *, min_age_minutes: int = 30, max_age_minutes: int = 90, expire_after_hours: float | None = None
) -> dict:
    created = scan_abandoned_orders(db, min_age_minutes=min_age_minutes, max_age_minutes=max_age_minutes)
    closed = close_stale_cases(db, abandoned_after_hours=expire_after_hours)
    return {"cases_created": created, "cases_expired": closed}


def scan_abandoned_orders(db: Session, *, min_age_minutes: int, max_age_minutes: int) -> list[str]:
    """Orders created 30 to 90 minutes ago and still not paid (spec 7.3)."""
    from app.pipelines import checkout_abandonment  # deferred: avoid import cycle

    now = datetime.now(timezone.utc)
    tracked_ids = [
        order.id
        for order in list_scannable_orders(
            db,
            older_than=now - timedelta(minutes=min_age_minutes),
            newer_than=now - timedelta(minutes=max_age_minutes),
        )
    ]
    created = []
    for tracked_id in tracked_ids:
        try:  # each order is its own transaction, so one bad order spoils nothing
            case_id, is_new = checkout_abandonment.check_order(db, tracked_id)
            db.commit()
        except Exception:  # noqa: BLE001 - the next scan tries it again
            db.rollback()
            logger.exception("Checking order %s failed", tracked_id)
            continue
        if case_id:
            actions.run_case_actions(db, case_id)
        if is_new:
            created.append(case_id)
    return created


def close_stale_cases(db: Session, *, abandoned_after_hours: float | None = None) -> list[str]:
    """Close cases that nobody paid in time. The provider is asked first, in
    case the money arrived and the webhook did not."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    if abandoned_after_hours is None:
        abandoned_after_hours = settings.default_link_expiry_hours  # not while the link still works
    is_abandonment = RecoveryCase.pipeline == PipelineType.CHECKOUT_ABANDONMENT.value
    old = now - timedelta(hours=settings.case_max_age_hours)
    started = func.coalesce(RecoveryCase.clock_from, RecoveryCase.created_at)
    stmt = select(RecoveryCase.id).where(
        RecoveryCase.status.in_([s.value for s in _CAN_RUN_OUT]),
        or_(
            started < old,
            is_abandonment
            & (RecoveryCase.status == CaseStatus.PAYMENT_PENDING.value)
            & (RecoveryCase.updated_at < now - timedelta(hours=abandoned_after_hours)),
        ),
    )

    closed = []
    for case_id in list(db.scalars(stmt)):
        try:
            case = db.get(RecoveryCase, case_id, populate_existing=True)
            if not recheck.recheck_case(db, case):
                abandoned = (
                    case.pipeline == PipelineType.CHECKOUT_ABANDONMENT.value
                    and case.status == CaseStatus.PAYMENT_PENDING.value
                )
                status = CaseStatus.ABANDONED_UNRECOVERED if abandoned else CaseStatus.EXPIRED
                transition_case(db, case, status, metadata={"reason": "no_payment_within_window"})
                closed.append(case_id)
            db.commit()
        except Exception:  # noqa: BLE001 - the next run tries it again
            db.rollback()
            logger.exception("Closing case %s failed", case_id)
            continue
        actions.run_case_actions(db, case_id)
    return closed


def reconcile_if_due(db: Session) -> bool:
    last = db.scalar(select(func.max(ReconciliationRun.started_at)))
    if last is not None:
        last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
        if utcnow() - last < RECONCILE_EVERY:
            return False
    reconciliation.run(db)
    return True


class BackgroundWorker:
    """The thread used when there is no Celery."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="revenant-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _loop(self) -> None:
        from app import demo_data  # deferred: avoid import cycle

        self._run(demo_data.fill_if_empty)  # here, so that the API answers meanwhile
        next_scan = time.monotonic() + SCAN_SECONDS
        while not self._stop.wait(QUEUE_SECONDS):
            self._run(drain_queues)
            if time.monotonic() >= next_scan:
                next_scan = time.monotonic() + SCAN_SECONDS
                self._run(scan_and_close)
                self._run(reconcile_if_due)

    @staticmethod
    def _run(task) -> None:
        try:
            with SessionLocal() as db:
                task(db)
        except Exception:  # noqa: BLE001 - keep the thread alive
            logger.exception("Background task %s failed", task.__name__)
