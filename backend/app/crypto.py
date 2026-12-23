"""Everything that depends on DATA_KEY: encrypting customer data, looking
customers up without storing who they are, and sealing the audit log.

Each use gets its own key derived from DATA_KEY, so a value made for one use
means nothing in another.
"""
import base64
import hashlib
import hmac
import os
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import get_settings

_VERSION = "v1:"
_NONCE_BYTES = 12
MIN_KEY_LENGTH = 32
# Only for the demo, whose customers are invented. It is public.
_DEMO_KEY = "revenant-demo-key-which-protects-nothing"


class DataKeyError(RuntimeError):
    pass


def master_key() -> str:
    settings = get_settings()
    if settings.data_key:
        if len(settings.data_key) < MIN_KEY_LENGTH:
            raise DataKeyError(f"DATA_KEY must have at least {MIN_KEY_LENGTH} characters")
        return settings.data_key
    if settings.demo_mode:
        return _DEMO_KEY
    raise DataKeyError("Set DATA_KEY. Without it customer data cannot be protected (see .env.example)")


@lru_cache
def _derive(master: str, use: str) -> bytes:
    return hmac.new(master.encode(), f"revenant/{use}".encode(), hashlib.sha256).digest()


def encrypt(text: str, context: str) -> str:
    """AES-256-GCM. `context` is the table and column, so a value that is moved
    to another column cannot be read there."""
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(_derive(master_key(), "encrypt")).encrypt(nonce, text.encode(), context.encode())
    return _VERSION + base64.b64encode(nonce + sealed).decode()


def decrypt(value: str, context: str) -> str:
    if not value.startswith(_VERSION):
        raise DataKeyError(f"{context} holds a value that is not encrypted. Run `alembic upgrade head`")
    raw = base64.b64decode(value[len(_VERSION) :])
    cipher = AESGCM(_derive(master_key(), "encrypt"))
    try:
        return cipher.decrypt(raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], context.encode()).decode()
    except InvalidTag as exc:
        raise DataKeyError(f"{context} cannot be read: DATA_KEY has changed, or the value was altered") from exc


def lookup_key(kind: str, value: str) -> str:
    """Always the same for the same value, and useless without DATA_KEY. A plain
    hash would not do: phone numbers and emails are easy to guess."""
    return hmac.new(_derive(master_key(), f"lookup/{kind}"), value.encode(), hashlib.sha256).hexdigest()[:32]


def email_key(email: str | None) -> str | None:
    value = (email or "").strip().lower()
    return lookup_key("email", value) if value else None


def audit_hash(data: bytes) -> str:
    return hmac.new(_derive(master_key(), "audit"), data, hashlib.sha256).hexdigest()
