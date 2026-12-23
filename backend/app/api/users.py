"""Accounts. Admins only, and an admin cannot approve payments."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.common import api_error
from app.api.security import may_manage_users
from app.api.serializers import iso
from app.db.models import User
from app.db.session import get_db
from app.domain.enums import Role
from app.services import auth
from app.services.auth import CurrentUser

router = APIRouter(prefix="/users", tags=["users"], dependencies=[Depends(may_manage_users)])


class CreateUserRequest(BaseModel):
    username: str = Field(max_length=100)
    role: Role
    password: str = Field(max_length=1000)


class ChangeUserRequest(BaseModel):
    role: Role | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, max_length=1000)


def _to_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "is_active": user.is_active,
        "demo": user.demo,
        "created_at": iso(user.created_at),
    }


@router.get("")
def list_users(db: Session = Depends(get_db)):
    return {"data": [_to_dict(u) for u in db.scalars(select(User).order_by(User.username))]}


@router.post("")
def create_user(body: CreateUserRequest, by: CurrentUser = Depends(may_manage_users), db: Session = Depends(get_db)):
    try:
        user = auth.create_user(
            db, username=body.username, role=body.role, password=body.password, actor=by.username, demo=by.demo
        )
    except auth.AuthError as exc:
        raise api_error(400, "USER_NOT_CREATED", str(exc)) from exc
    db.commit()
    return {"data": _to_dict(user)}


@router.patch("/{user_id}")
def change_user(
    user_id: str, body: ChangeUserRequest, by: CurrentUser = Depends(may_manage_users), db: Session = Depends(get_db)
):
    user = db.get(User, user_id)
    if user is None:
        raise api_error(404, "NOT_FOUND", f"No user {user_id}")
    try:
        auth.change_user(db, user, by=by, role=body.role, is_active=body.is_active, password=body.password)
    except auth.AuthError as exc:
        raise api_error(409, "USER_NOT_CHANGED", str(exc)) from exc
    db.commit()
    return {"data": _to_dict(user)}
