"""Signing in and out. The routes here are open, or check the user themselves."""
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.common import api_error
from app.api.security import COOKIE, check_origin, current_user
from app.config import get_settings
from app.db.repositories import record_audit
from app.db.session import get_db
from app.domain.enums import PERMISSIONS, AuditEventType, Role
from app.services import auth
from app.services.auth import CurrentUser

router = APIRouter(tags=["auth"], dependencies=[Depends(check_origin)])


class LoginRequest(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=1000)


class DemoLoginRequest(BaseModel):
    role: Role


class PasswordRequest(BaseModel):
    current_password: str = Field(max_length=1000)
    new_password: str = Field(max_length=1000)


def _user_to_dict(username: str, role: str, demo: bool) -> dict:
    permissions = sorted(p.value for p in PERMISSIONS[Role(role)])
    return {"username": username, "role": role, "permissions": permissions, "demo": demo}


def _answer(response: Response, user, token: str) -> dict:
    settings = get_settings()
    response.set_cookie(
        COOKIE,
        token,
        max_age=settings.session_hours * 3600,
        httponly=True,  # no script can read it
        samesite="strict",
        secure=settings.uses_secure_cookie,
    )
    return {"data": _user_to_dict(user.username, user.role, user.demo)}


@router.get("/auth/session")
def get_session(request: Request, db: Session = Depends(get_db)):
    """What the sign-in page needs to know. `user` is null if nobody is signed in."""
    user = auth.user_of_token(db, request.cookies.get(COOKIE))
    return {
        "data": {
            "user": _user_to_dict(user.username, user.role.value, user.demo) if user else None,
            "demo_mode": get_settings().demo_mode,
        }
    }


@router.post("/auth/login")
def log_in(body: LoginRequest, response: Response, db: Session = Depends(get_db)):
    result = auth.log_in(db, body.username, body.password)
    if result is None:
        raise api_error(
            401, "WRONG_LOGIN", "Wrong username or password. After 5 wrong tries an account is locked for 15 minutes."
        )
    return _answer(response, *result)


@router.post("/demo/login")
def log_in_to_demo(body: DemoLoginRequest, response: Response, db: Session = Depends(get_db)):
    """Demo only: try any role without an account."""
    if not get_settings().demo_mode:
        raise api_error(404, "NOT_FOUND", "Only available in demo mode")
    return _answer(response, *auth.log_in_to_demo(db, body.role))


@router.post("/auth/logout")
def log_out(response: Response, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    auth.end_session(db, user.session_id)
    record_audit(db, case_id=None, event_type=AuditEventType.SIGNED_OUT, actor=user.username)
    db.commit()
    response.delete_cookie(COOKIE)
    return {"data": None}


@router.post("/auth/password")
def change_password(body: PasswordRequest, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    try:
        auth.change_own_password(db, user, current=body.current_password, new=body.new_password)
    except auth.AuthError as exc:
        raise api_error(400, "PASSWORD_NOT_CHANGED", str(exc)) from exc
    return {"data": None}
