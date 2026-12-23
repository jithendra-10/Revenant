"""Who is asking, and may they? main.py puts `current_user` in front of every
route except health, webhooks and signing in, so a new route is closed until
somebody opens it."""
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.api.common import api_error
from app.config import get_settings
from app.db.repositories import record_audit
from app.db.session import get_db
from app.domain.enums import AuditEventType, Permission
from app.services import auth
from app.services.auth import CurrentUser

COOKIE = "revenant_session"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def check_origin(request: Request) -> None:
    """The browser sends the cookie by itself, so another website could use it
    to send a request. SameSite stops most of that; this stops the rest."""
    origin = request.headers.get("origin")
    if request.method in _SAFE_METHODS or origin is None or origin in get_settings().cors_origin_list:
        return
    if urlsplit(origin).netloc != request.headers.get("host"):
        raise api_error(403, "WRONG_ORIGIN", "This website may not send requests here")


def current_user(
    request: Request, db: Session = Depends(get_db), _: None = Depends(check_origin)
) -> CurrentUser:
    user = auth.user_of_token(db, request.cookies.get(COOKIE))
    if user is None:
        raise api_error(401, "NOT_SIGNED_IN", "Sign in first")
    return user


def needs(permission: Permission):
    def check(
        request: Request, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)
    ) -> CurrentUser:
        if not user.may(permission):
            record_audit(
                db,
                case_id=request.path_params.get("case_id"),
                event_type=AuditEventType.ACCESS_DENIED,
                actor=user.username,
                metadata={"request": f"{request.method} {request.scope['route'].path}", "role": user.role.value},
            )
            db.commit()
            raise api_error(403, "NOT_ALLOWED", f"Your role ({user.role.value}) may not do this")
        return user

    return check


may_operate = needs(Permission.OPERATE)
may_approve = needs(Permission.APPROVE)
may_manage_users = needs(Permission.MANAGE_USERS)
