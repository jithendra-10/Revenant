"""Accounts, passwords and sessions.

A session is a random token in a cookie. Only its hash is stored, so a copy of
the database does not let anyone in, and deleting the row signs the user out at
once. Role and status are read on every request for the same reason.
"""
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, case, delete, or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import User, UserSession, utcnow
from app.db.repositories import record_audit
from app.domain.enums import PERMISSIONS, AuditEventType, Permission, Role

MIN_PASSWORD, MAX_PASSWORD = 12, 128
MAX_FAILURES = 5
LOCK = timedelta(minutes=15)
DEMO_PREFIX = "demo-"
_USERNAME = re.compile(r"[a-z][a-z0-9._-]{1,31}")
_RESERVED = {"system", "operator"}  # used in the audit log for other things
_SCRYPT = {"n": 2**14, "r": 8, "p": 5}  # an OWASP recommendation; 16 MB and about 0.1 s


class AuthError(ValueError):
    """The message can be shown to the user."""


@dataclass(frozen=True)
class CurrentUser:
    id: str
    username: str
    role: Role
    demo: bool
    session_id: str

    def may(self, permission: Permission) -> bool:
        return permission in PERMISSIONS[self.role]


# --- passwords -----------------------------------------------------------------


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"scrypt${salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT).hex()}"


def _matches(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
    return hmac.compare_digest(actual, bytes.fromhex(digest))


# Checked when there is no such user, so the time taken does not tell.
_NOBODY = f"scrypt${'00' * 16}${'00' * 64}"


def _check_new_password(password: str) -> None:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AuthError(f"A password needs {MIN_PASSWORD} to {MAX_PASSWORD} characters")


def check_password(db: Session, user: User | None, password: str) -> bool:
    """Commits. The attempt is counted before the password is looked at, so many
    guesses at the same moment cannot get around the limit."""
    allowed = False
    if user is not None:
        long_ago = utcnow() - LOCK
        old = or_(User.last_failed_at.is_(None), User.last_failed_at <= long_ago)
        counted = db.execute(
            update(User)
            .where(User.id == user.id, or_(User.failed_logins < MAX_FAILURES, old))
            .values(failed_logins=case((old, 1), else_=User.failed_logins + 1), last_failed_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        db.commit()
        allowed = counted.rowcount == 1
    known = user is not None and user.password_hash is not None
    correct = _matches(password[: MAX_PASSWORD + 1], user.password_hash if known else _NOBODY)
    if not (allowed and known and correct):
        return False
    user.failed_logins, user.last_failed_at = 0, None
    db.commit()
    return True


# --- sessions ------------------------------------------------------------------


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, user: User) -> str:
    """Returns the token for the cookie. The caller commits."""
    now = utcnow()
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))
    token = secrets.token_urlsafe(32)
    expires = now + timedelta(hours=get_settings().session_hours)
    db.add(UserSession(id=_digest(token), user_id=user.id, expires_at=expires))
    return token


def end_session(db: Session, session_id: str) -> None:
    db.execute(delete(UserSession).where(UserSession.id == session_id))


def _end_sessions(db: Session, user: User, *, keep: str | None = None) -> None:
    stmt = delete(UserSession).where(UserSession.user_id == user.id)
    db.execute(stmt.where(UserSession.id != keep) if keep else stmt)


def _usable(user: User) -> bool:
    """Demo accounts need no password, so they must not outlive demo mode."""
    return user.is_active and (not user.demo or get_settings().demo_mode)


def user_of_token(db: Session, token: str | None, *, now: datetime | None = None) -> CurrentUser | None:
    if not token:
        return None
    row = db.execute(
        select(User, UserSession.id)
        .join(UserSession, and_(UserSession.user_id == User.id))
        .where(UserSession.id == _digest(token), UserSession.expires_at > (now or utcnow()))
    ).first()
    if row is None or not _usable(row[0]):
        return None
    user = row[0]
    return CurrentUser(user.id, user.username, Role(user.role), user.demo, row[1])


def log_in(db: Session, username: str, password: str) -> tuple[User, str] | None:
    """Commits. None for a wrong name, a wrong password and a locked account
    alike."""
    user = db.scalar(select(User).where(User.username == username.strip().lower()))
    if not check_password(db, user, password) or not _usable(user):
        # Not the name that was typed: it may be a password in the wrong field.
        actor = user.username if user else "system"
        reason = "wrong_password_or_locked" if user else "unknown_user"
        record_audit(
            db, case_id=None, event_type=AuditEventType.SIGN_IN_FAILED, actor=actor, metadata={"reason": reason}
        )
        db.commit()
        return None
    return user, _signed_in(db, user)


def log_in_to_demo(db: Session, role: Role) -> tuple[User, str]:
    """Commits. The caller checks that this is a demo."""
    username = DEMO_PREFIX + role.value
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(username=username, role=role.value, demo=True)
        db.add(user)
        db.flush()
    # Visitors share these accounts, and one of them may have been the admin.
    user.role, user.is_active = role.value, True
    return user, _signed_in(db, user)


def _signed_in(db: Session, user: User) -> str:
    token = start_session(db, user)
    record_audit(
        db, case_id=None, event_type=AuditEventType.SIGNED_IN, actor=user.username, metadata={"role": user.role}
    )
    db.commit()
    return token


# --- accounts ------------------------------------------------------------------


def create_user(db: Session, *, username: str, role: Role, password: str, actor: str, demo: bool = False) -> User:
    username = username.strip().lower()
    if not _USERNAME.fullmatch(username) or username in _RESERVED or username.startswith(DEMO_PREFIX):
        raise AuthError(
            "Choose another username: 2 to 32 lower-case letters, digits, dots or dashes, starting with a letter"
        )
    _check_new_password(password)
    if db.scalar(select(User.id).where(User.username == username)):
        raise AuthError("This username is taken")
    user = User(username=username, role=role.value, password_hash=hash_password(password), demo=demo)
    db.add(user)
    record_audit(
        db,
        case_id=None,
        event_type=AuditEventType.USER_CREATED,
        actor=actor,
        metadata={"username": username, "role": role.value},
    )
    return user


def change_user(
    db: Session,
    user: User,
    *,
    by: CurrentUser,
    role: Role | None = None,
    is_active: bool | None = None,
    password: str | None = None,
) -> None:
    """The user is signed out everywhere, so the change counts at once."""
    if user.id == by.id:
        raise AuthError("You cannot change your own account here. Ask another admin")
    if by.demo and not user.demo:
        raise AuthError("A demo admin can only change demo accounts")
    if password is not None:
        if user.password_hash is None:
            raise AuthError("Demo accounts have no password")
        _check_new_password(password)
        user.password_hash = hash_password(password)
        user.failed_logins, user.last_failed_at = 0, None
    if role is not None:
        user.role = role.value
    if is_active is not None:
        user.is_active = is_active
    _end_sessions(db, user)
    changed = {"role": role.value if role else None, "is_active": is_active, "password": password and "changed"}
    record_audit(
        db,
        case_id=None,
        event_type=AuditEventType.USER_CHANGED,
        actor=by.username,
        metadata={"username": user.username, **{k: v for k, v in changed.items() if v is not None}},
    )


def change_own_password(db: Session, by: CurrentUser, *, current: str, new: str) -> None:
    """Commits. Signs the user out everywhere else."""
    user = db.get(User, by.id)
    if user.password_hash is None:
        raise AuthError("Demo accounts have no password")
    _check_new_password(new)
    if not check_password(db, user, current):
        raise AuthError("The current password is wrong, or was wrong too often. Try again in 15 minutes")
    user.password_hash = hash_password(new)
    _end_sessions(db, user, keep=by.session_id)
    record_audit(
        db,
        case_id=None,
        event_type=AuditEventType.USER_CHANGED,
        actor=by.username,
        metadata={"username": by.username, "password": "changed"},
    )
    db.commit()
