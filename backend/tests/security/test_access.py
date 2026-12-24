"""Who can do what, and that the audit log names the right person."""
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select, update

from app.api.security import COOKIE
from app.config import get_settings
from app.db.models import Approval, AuditLog, User, UserSession, utcnow
from app.domain.enums import Permission, Role
from app.services import auth

PASSWORD = "correct horse battery"
OPEN = {
    ("GET", "/health"),
    ("GET", "/health/ready"),
    ("GET", "/monitoring/prometheus"),  # needs its own token
    ("POST", "/webhooks/{provider_name}"),
    ("GET", "/auth/session"),
    ("POST", "/auth/login"),
    ("POST", "/demo/login"),
}
# Every route that changes something and is not for every signed-in user.
NEEDS = {
    ("POST", "/cases/{case_id}/recommend"): Permission.OPERATE,
    ("POST", "/cases/{case_id}/execute"): Permission.OPERATE,
    ("POST", "/cases/{case_id}/stop"): Permission.OPERATE,
    ("POST", "/cases/{case_id}/recheck"): Permission.OPERATE,
    ("POST", "/queue/{kind}/{row_id}/retry"): Permission.OPERATE,
    ("POST", "/reconciliation"): Permission.OPERATE,
    ("POST", "/evaluation/run"): Permission.OPERATE,
    ("POST", "/cases/{case_id}/approve"): Permission.APPROVE,
    ("POST", "/cases/{case_id}/reject"): Permission.APPROVE,
    ("POST", "/approvals/{case_id}/approve"): Permission.APPROVE,
    ("POST", "/approvals/{case_id}/reject"): Permission.APPROVE,
    ("GET", "/users"): Permission.MANAGE_USERS,
    ("POST", "/users"): Permission.MANAGE_USERS,
    ("PATCH", "/users/{user_id}"): Permission.MANAGE_USERS,
}
OWN_ACCOUNT = {("POST", "/auth/logout"), ("POST", "/auth/password")}
ALLOWED = {
    Role.VIEWER: set(),
    Role.OPERATOR: {Permission.OPERATE},
    Role.APPROVER: {Permission.APPROVE},
    Role.ADMIN: {Permission.MANAGE_USERS},
}


def _routes():
    from app.main import app

    return {(method, r.path) for r in app.routes if isinstance(r, APIRoute) for method in r.methods}


def _call(client, method, path):
    for name in ("case_id", "row_id", "user_id", "receipt_id", "run_id", "stored_id"):
        path = path.replace("{%s}" % name, "none")
    return client.request(method, path.replace("{kind}", "event"), json=None if method == "GET" else {})


def _waiting_case(client) -> str:
    return client.post("/demo/events/replay", json={"amount": 1_500_000}).json()["data"]["case_id"]


def _add_user(db, name="asha", role=Role.OPERATOR) -> User:
    user = auth.create_user(db, username=name, role=role, password=PASSWORD, actor="system")
    db.commit()
    return user


def _log_in(client, name="asha", password=PASSWORD) -> int:
    return client.post("/auth/login", json={"username": name, "password": password}).status_code


# --- roles ---------------------------------------------------------------------


def test_every_route_is_closed_unless_listed(nobody):
    for method, path in _routes() - OPEN:
        assert _call(nobody, method, path).status_code == 401, (method, path)


def test_every_changing_route_has_a_known_permission():
    changing = {(m, p) for m, p in _routes() if m != "GET" and not p.startswith("/demo/")}
    assert changing - OPEN - OWN_ACCOUNT <= set(NEEDS)


@pytest.mark.parametrize("role", list(Role))
def test_each_role_can_only_do_its_own_work(sign_in, role):
    client = sign_in(role)
    for (method, path), permission in NEEDS.items():
        refused = _call(client, method, path).status_code == 403
        assert refused == (permission not in ALLOWED[role]), (method, path)
    assert client.get("/cases").status_code == 200


@pytest.mark.parametrize("role", ["viewer", "operator", "admin"])
@pytest.mark.parametrize("prefix", ["/cases", "/approvals"])
def test_only_an_approver_can_approve(client, sign_in, db_session, role, prefix):
    case_id = _waiting_case(client)
    other = client if role == "operator" else sign_in(role)
    assert other.post(f"{prefix}/{case_id}/approve", json={"actor": "test-approver"}).status_code == 403

    assert client.get(f"/cases/{case_id}").json()["data"]["status"] == "APPROVAL_REQUIRED"
    assert db_session.scalar(select(Approval)) is None
    denied = db_session.scalar(select(AuditLog).where(AuditLog.event_type == "ACCESS_DENIED"))
    assert (denied.actor, denied.case_id) == (f"test-{role}", case_id)


def test_the_audit_log_names_who_is_signed_in_not_who_the_request_claims(client, approver, db_session):
    case_id = _waiting_case(client)
    assert approver.post(f"/approvals/{case_id}/approve", json={"actor": "somebody-else"}).status_code == 200
    client.post(f"/cases/{case_id}/recheck")
    client.post(f"/cases/{case_id}/stop", json={"actor": "somebody-else"})

    assert db_session.scalar(select(Approval)).actor == "test-approver"
    rows = db_session.execute(select(AuditLog.event_type, AuditLog.actor)).all()
    by_event = {event: actor for event, actor in rows}
    assert by_event["APPROVED"] == by_event["ACTION_EXECUTED"] == "test-approver"
    assert by_event["MANUAL_REQUEST"] == by_event["CASE_STOPPED"] == "test-operator"
    assert "somebody-else" not in by_event.values()


# --- signing in ------------------------------------------------------------------


def test_sign_in_and_out(nobody, db_session):
    _add_user(db_session)
    response = nobody.post("/auth/login", json={"username": " Asha ", "password": PASSWORD})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert nobody.get("/auth/session").json()["data"]["user"] == {
        "username": "asha", "role": "operator", "permissions": ["operate"], "demo": False
    }  # fmt: skip

    token = nobody.cookies[COOKIE]
    assert db_session.scalar(select(UserSession)).id != token  # the database has only its hash
    nobody.post("/auth/logout")
    nobody.cookies.set(COOKIE, token)
    assert nobody.get("/cases").status_code == 401


def test_wrong_name_and_wrong_password_look_the_same(nobody, db_session):
    _add_user(db_session)
    wrong = nobody.post("/auth/login", json={"username": "asha", "password": "x"})
    unknown = nobody.post("/auth/login", json={"username": "hunter2-in-the-wrong-field", "password": "x"})
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
    assert "hunter2" not in str(_log_rows(db_session))


def _log_rows(db) -> list:
    return [(a.actor, a.event_metadata) for a in db.scalars(select(AuditLog))]


def test_five_wrong_passwords_lock_the_account_for_a_while(nobody, db_session):
    user = _add_user(db_session)
    assert [_log_in(nobody, password="guess") for _ in range(5)] == [401] * 5
    assert _log_in(nobody) == 401  # even the right one

    db_session.execute(update(User).values(last_failed_at=utcnow() - auth.LOCK - timedelta(seconds=1)))
    db_session.commit()
    assert _log_in(nobody, password="guess") == 401
    assert _log_in(nobody) == 200  # that was one new failure, not the sixth
    db_session.refresh(user)
    assert user.failed_logins == 0


def test_a_session_ends(client, db_session):
    assert client.get("/cases").status_code == 200
    db_session.execute(update(UserSession).values(expires_at=utcnow() - timedelta(seconds=1)))
    db_session.commit()
    assert client.get("/cases").status_code == 401


def test_other_websites_cannot_use_the_cookie(client):
    evil = {"origin": "https://evil.example"}
    assert client.post("/reconciliation", headers=evil).status_code == 403
    assert client.post("/auth/login", headers=evil, json={"username": "a", "password": "b"}).status_code == 403
    for origin in (get_settings().cors_origin_list[0], "http://testserver"):
        assert client.post("/reconciliation", headers={"origin": origin}).status_code == 200


# --- accounts --------------------------------------------------------------------


def test_an_admin_manages_accounts(nobody, sign_in, db_session):
    admin = sign_in("admin")
    new = {"username": "asha", "role": "operator", "password": PASSWORD}
    user_id = admin.post("/users", json=new).json()["data"]["id"]
    assert admin.post("/users", json=new).status_code == 400  # taken
    assert _log_in(nobody) == 200
    assert nobody.post("/reconciliation").status_code == 200

    # A change counts at once: the open session is over.
    assert admin.patch(f"/users/{user_id}", json={"role": "viewer"}).status_code == 200
    assert nobody.get("/cases").status_code == 401
    assert _log_in(nobody) == 200
    assert nobody.post("/reconciliation").status_code == 403

    admin.patch(f"/users/{user_id}", json={"is_active": False})
    assert _log_in(nobody) == 401
    assert "password_hash" not in admin.get("/users").text
    log = _log_rows(db_session)
    assert ("test-admin", {"username": "asha", "role": "viewer"}) in log
    assert PASSWORD not in str(log)


def test_an_admin_cannot_change_their_own_role(sign_in, db_session):
    admin = sign_in("admin")
    me = db_session.scalar(select(User).where(User.username == "test-admin"))
    assert admin.patch(f"/users/{me.id}", json={"role": "approver"}).status_code == 409


@pytest.mark.parametrize("bad", [{"password": "short"}, {"username": "system"}, {"username": "demo-x"}, {"username": "A B"}])
def test_bad_accounts_are_refused(sign_in, bad):
    new = {"username": "asha", "role": "operator", "password": PASSWORD, **bad}
    assert sign_in("admin").post("/users", json=new).status_code == 400


def test_changing_your_password_ends_your_other_sessions(nobody, db_session):
    _add_user(db_session)
    _log_in(nobody)
    old = nobody.cookies[COOKIE]
    nobody.cookies.clear()
    _log_in(nobody)
    change = {"current_password": "wrong", "new_password": "a new long password"}
    assert nobody.post("/auth/password", json=change).status_code == 400
    assert nobody.post("/auth/password", json={**change, "current_password": PASSWORD}).status_code == 200
    assert nobody.get("/cases").status_code == 200
    nobody.cookies.clear()
    nobody.cookies.set(COOKIE, old)
    assert nobody.get("/cases").status_code == 401
    assert (_log_in(nobody), _log_in(nobody, password="a new long password")) == (401, 200)


# --- the demo --------------------------------------------------------------------


def test_demo_accounts_stop_working_outside_the_demo(nobody, monkeypatch, db_session):
    assert nobody.post("/demo/login", json={"role": "admin"}).status_code == 200
    real = _add_user(db_session, "real-admin", Role.ADMIN)
    assert nobody.patch(f"/users/{real.id}", json={"password": PASSWORD}).status_code == 409
    nobody.post("/users", json={"username": "sleeper", "role": "approver", "password": PASSWORD})

    live = get_settings().model_copy(update={"demo_mode": False})
    monkeypatch.setattr("app.services.auth.get_settings", lambda: live)
    monkeypatch.setattr("app.api.auth.get_settings", lambda: live)
    assert nobody.get("/users").status_code == 401
    assert nobody.post("/demo/login", json={"role": "admin"}).status_code == 404
    assert _log_in(nobody, "sleeper") == 401  # a demo admin cannot leave a way in
    assert _log_in(nobody, "real-admin") == 200
