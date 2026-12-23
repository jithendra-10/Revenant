"""Changes to the audit log are found."""
from datetime import datetime, timezone
from threading import Thread

import pytest
from sqlalchemy import delete, insert, select, text, update

from app import manage
from app.db import audit_chain
from app.db.models import AuditLog
from app.db.repositories import record_audit
from app.db.session import SessionLocal
from app.domain.enums import AuditEventType, Role
from app.services import auth


def _write(db, count=1, **metadata) -> None:
    for number in range(count):
        record_audit(
            db, case_id="case_1", event_type=AuditEventType.APPROVED, actor="asha",
            metadata={"number": number, "score": 0.1 + 0.2, "text": "₹ ok", **metadata},
        )  # fmt: skip
    db.commit()


@pytest.fixture
def log(db_session):
    _write(db_session, 3)
    _write(db_session, 2)
    return db_session


def _tamper(db, statement) -> audit_chain.ChainReport:
    db.execute(statement.execution_options(synchronize_session=False))
    db.commit()
    db.expire_all()
    return audit_chain.verify(db)


def test_an_untouched_log_is_intact(log):
    report = audit_chain.verify(log)
    assert (report.intact, report.checked) == (True, 5)
    assert audit_chain.verify(log, checkpoint=report.checkpoint).intact


@pytest.mark.parametrize(
    "change",
    [
        {"actor": "someone-else"},
        {"event_type": "REJECTED"},
        {"case_id": "case_2"},
        {"event_metadata": {"number": 1}},
        {"timestamp": datetime(2020, 1, 1, tzinfo=timezone.utc)},
        {"after_state": "RECOVERED"},
        {"hash": "0" * 64},
    ],
    ids=lambda c: next(iter(c)),
)
def test_an_edited_row_is_found(log, change):
    report = _tamper(log, update(AuditLog).where(AuditLog.seq == 2).values(**change))
    assert (report.intact, report.broken_at, report.checked) == (False, 2, 1)


def test_a_removed_row_is_found(log):
    assert _tamper(log, delete(AuditLog).where(AuditLog.seq == 3)).broken_at == 3


def test_closing_the_gap_does_not_hide_it(log):
    log.execute(delete(AuditLog).where(AuditLog.seq == 3))
    log.execute(update(AuditLog).where(AuditLog.seq == 4).values(seq=3))
    assert _tamper(log, update(AuditLog).where(AuditLog.seq == 5).values(seq=4)).broken_at == 3


def test_a_row_from_elsewhere_is_found_and_never_sealed(log):
    forged = insert(AuditLog).values(id="forged", event_type="APPROVED", actor="asha")
    assert "not written by this application" in _tamper(log, forged).problem
    _write(log)  # the next commit of the app must not adopt it
    assert log.scalar(select(AuditLog.seq).where(AuditLog.id == "forged")) is None


def test_a_cut_off_end_needs_the_checkpoint(log):
    checkpoint = audit_chain.verify(log).checkpoint
    assert _tamper(log, delete(AuditLog).where(AuditLog.seq > 3)).intact  # the chain alone cannot know
    assert not audit_chain.verify(log, checkpoint=checkpoint).intact
    _write(log, 2)  # refilled with other rows
    assert "replaced" in audit_chain.verify(log, checkpoint=checkpoint).problem


def test_the_chain_cannot_be_rebuilt_without_the_key(log, monkeypatch):
    settings = audit_chain.crypto.get_settings().model_copy(update={"data_key": "x" * 40})
    monkeypatch.setattr("app.crypto.get_settings", lambda: settings)
    assert audit_chain.verify(log).broken_at == 1


def test_rolled_back_rows_leave_no_gap(db_session):
    _write(db_session)
    record_audit(db_session, case_id=None, event_type=AuditEventType.APPROVED)
    db_session.rollback()
    with db_session.begin_nested():
        record_audit(db_session, case_id=None, event_type=AuditEventType.APPROVED)
    try:
        with db_session.begin_nested():
            record_audit(db_session, case_id=None, event_type=AuditEventType.REJECTED)
            raise RuntimeError
    except RuntimeError:
        pass
    _write(db_session)
    assert (audit_chain.verify(db_session).intact, audit_chain.verify(db_session).checked) == (True, 3)


def test_many_writers_at_once_make_one_chain(db_session):
    def work():
        with SessionLocal() as db:
            for _ in range(5):
                _write(db, 2)

    threads = [Thread(target=work) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    report = audit_chain.verify(db_session)
    assert (report.problem, report.checked) == (None, 60)


def test_a_whole_recovery_is_in_the_chain(client, approver, db_session):
    case_id = client.post("/demo/events/replay", json={"amount": 1_500_000}).json()["data"]["case_id"]
    approver.post(f"/approvals/{case_id}/approve", json={"note": "fine"})
    client.post(f"/demo/cases/{case_id}/pay")
    data = client.get("/audit/verification").json()["data"]
    assert data["intact"] and data["checked"] == len(client.get("/audit").json()["data"]) > 10

    db_session.execute(text("UPDATE audit_log SET actor = 'nobody' WHERE event_type = 'APPROVED'"))
    db_session.commit()
    assert client.get("/audit/verification").json()["data"]["intact"] is False


def test_the_commands(log, capsys, monkeypatch):
    assert manage.main(["verify-audit"]) == 0
    checkpoint = capsys.readouterr().out.split()[-1]
    assert manage.main(["verify-audit", "--checkpoint", checkpoint]) == 0
    assert manage.main(["verify-audit", "--checkpoint", "nonsense"]) == 2
    _tamper(log, update(AuditLog).where(AuditLog.seq == 1).values(actor="x"))
    assert manage.main(["verify-audit"]) == 1
    assert "Entry 1 was changed" in capsys.readouterr().err

    monkeypatch.setattr("app.manage._read_password", lambda: "a long password")
    assert manage.main(["create-user", "asha", "--role", "admin"]) == 0
    assert auth.log_in(log, "asha", "a long password")[0].role == Role.ADMIN.value
    assert manage.main(["create-user", "asha", "--role", "admin"]) == 1
