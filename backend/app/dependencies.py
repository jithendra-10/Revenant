"""Shared FastAPI dependencies (DB session, settings)."""
from app.config import Settings, get_settings
from app.db.session import get_db

__all__ = ["get_db", "get_settings", "Settings"]
