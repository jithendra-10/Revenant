"""Makes changes to the audit log visible.

Every row gets a number and a hash over its content and the hash of the row
before it. Editing, removing or inserting a row breaks the chain at that place.
The hash needs DATA_KEY, so somebody who can only write to the database cannot
repair the chain.

Rows are numbered at the end of the transaction, right before the commit, one
transaction at a time. Doing it when the row is written would hold that lock
while the transaction still waits for other locks, which can deadlock.

What the chain alone cannot show is that the newest rows were cut off, or that
an older backup was put back. For that, keep the checkpoint that `verify`
returns somewhere else and pass it in the next time.
"""
import json
from dataclasses import dataclass
from datetime import timezone

from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session, object_session

from app import crypto
from app.db.models import AuditLog

FIRST = "0" * 64
_LOCK = 7_203_115  # any number that no other advisory lock uses
_PENDING = "unsealed_audit_rows"

FIELDS = (
    "id",
    "case_id",
    "event_type",
    "actor",
    "correlation_id",
    "before_state",
    "after_state",
    "event_metadata",
    "result",
    "timestamp",
)


def row_hash(previous: str, seq: int, row) -> str:
    """`row` has the attributes in FIELDS."""
    content = {name: getattr(row, name) for name in FIELDS}
    at = content["timestamp"]  # SQLite drops the timezone, PostgreSQL may return another one
    content["timestamp"] = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    content["event_metadata"] = json.loads(json.dumps(content["event_metadata"]))
    data = json.dumps([previous, seq, content], sort_keys=True, separators=(",", ":"))
    return crypto.audit_hash(data.encode())


@event.listens_for(AuditLog, "after_insert")
def _remember(_mapper, _connection, row: AuditLog) -> None:
    object_session(row).info.setdefault(_PENDING, []).append(row.id)


@event.listens_for(Session, "before_commit")
def _seal(session: Session) -> None:
    if session.in_nested_transaction():
        return
    session.flush()
    ids = session.info.pop(_PENDING, None)
    if not ids:
        return
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": _LOCK})
    # SQLite allows one writer at a time, and this transaction already wrote.
    head = session.execute(
        select(AuditLog.seq, AuditLog.hash).where(AuditLog.seq.is_not(None)).order_by(AuditLog.seq.desc()).limit(1)
    ).first()
    seq, previous = head or (0, FIRST)
    # Only rows of this session: a row that somebody else put in the table must
    # not get a seal. Rows that were rolled back are simply not there any more.
    rows = {row.id: row for row in session.scalars(select(AuditLog).where(AuditLog.id.in_(ids)))}
    for row_id in ids:
        if row_id in rows:
            seq += 1
            rows[row_id].seq = seq
            rows[row_id].hash = previous = row_hash(previous, seq, rows[row_id])


@dataclass
class ChainReport:
    checked: int
    checkpoint: str | None  # "number:hash" of the newest row
    problem: str | None = None
    broken_at: int | None = None  # number of the first row that is wrong

    @property
    def intact(self) -> bool:
        return self.problem is None


def verify(db: Session, *, checkpoint: str | None = None) -> ChainReport:
    expected_seq, expected_hash = None, None
    if checkpoint:
        number, _, expected_hash = checkpoint.partition(":")
        if not number.isdigit() or len(expected_hash) != len(FIRST):
            raise ValueError("A checkpoint looks like 1234:<64 characters>")
        expected_seq = int(number)

    checked, previous = 0, FIRST
    columns = [getattr(AuditLog, name) for name in (*FIELDS, "seq", "hash")]
    rows = db.execute(
        select(*columns).where(AuditLog.seq.is_not(None)).order_by(AuditLog.seq).execution_options(yield_per=1000)
    )

    def broken(problem: str, at: int | None) -> ChainReport:
        rows.close()
        return ChainReport(checked, f"{checked}:{previous}" if checked else None, problem, at)

    for row in rows:
        seq = checked + 1
        if row.seq != seq:
            return broken(f"Entry {seq} is missing", seq)
        if row.hash != row_hash(previous, seq, row):
            return broken(f"Entry {seq} was changed after it was written", seq)
        if seq == expected_seq and row.hash != expected_hash:
            return broken(f"Entry {seq} is not the one in the checkpoint: the log was replaced", seq)
        checked, previous = seq, row.hash
    if expected_seq and checked < expected_seq:
        return broken(f"The log ends at entry {checked}, but the checkpoint is entry {expected_seq}", checked + 1)
    unsealed = db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.seq.is_(None)))
    if unsealed:
        return broken(f"{unsealed} entries were not written by this application", None)
    return ChainReport(checked, f"{checked}:{previous}" if checked else None)
