"""Synchronous SQLAlchemy engine/session setup.

Sync sessions are used deliberately: FastAPI runs `def` (non-async) path
functions in a threadpool, and Celery workers are sync-native, so a single
session style avoids two DB access patterns for a hackathon-scoped backend.
"""
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

settings = get_settings()

# Errors must not quote the values of a failed statement.
engine_kwargs = {"future": True, "hide_parameters": True}
if settings.database_url.startswith("sqlite"):
    engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
else:
    engine_kwargs["pool_pre_ping"] = True

engine = create_engine(settings.database_url, **engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
