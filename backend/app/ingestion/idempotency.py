"""Redis-backed distributed locks used for action-level idempotency and to
prevent concurrent execution races on the same case (T-SEC-04). Webhook-level
idempotency lives in event_store.py, not here.
"""
import logging
import time

import redis

from app.config import get_settings

logger = logging.getLogger(__name__)

_redis_client: redis.Redis | None = None

# Locks are taken inside a database transaction, so waiting for a missing
# Redis every time would block other writers. After a failure, use the
# in-memory locks for a while before trying Redis again.
_RETRY_REDIS_SECONDS = 30
_redis_down_until = 0.0
_in_memory_locks: dict[str, float] = {}


def get_redis() -> redis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(
            get_settings().redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,  # without Redis, reach the fallback quickly
        )
    return _redis_client


def _redis_failed(exc: redis.RedisError) -> None:
    global _redis_down_until
    _redis_down_until = time.time() + _RETRY_REDIS_SECONDS
    logger.warning("Redis is not available (%s); using locks in this process only", type(exc).__name__)


def acquire_lock(key: str, ttl_seconds: int = 30) -> bool:
    """Return True if the lock was acquired, False if already held by another request."""
    now = time.time()
    if now >= _redis_down_until:
        try:
            return bool(get_redis().set(name=f"lock:{key}", value="1", nx=True, ex=ttl_seconds))
        except redis.RedisError as exc:
            _redis_failed(exc)

    # Fallback for local standalone execution without Redis
    if _in_memory_locks.get(key, 0) > now:
        return False
    _in_memory_locks[key] = now + ttl_seconds
    return True


def release_lock(key: str) -> None:
    if _in_memory_locks.pop(key, None) is not None:
        return
    try:
        get_redis().delete(f"lock:{key}")
    except redis.RedisError as exc:
        _redis_failed(exc)
