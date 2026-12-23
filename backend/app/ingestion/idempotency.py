"""Redis-backed distributed locks used for action-level idempotency and to
prevent concurrent execution races on the same case (T-SEC-04). Webhook-level
idempotency lives in event_store.py, not here.
"""
import redis

from app.config import get_settings

_redis_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(
            get_settings().redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,  # without Redis, reach the fallback quickly
        )
    return _redis_client


_in_memory_locks: dict[str, float] = {}


def acquire_lock(key: str, ttl_seconds: int = 30) -> bool:
    """Return True if the lock was acquired, False if already held by another request."""
    import time
    now = time.time()
    try:
        return bool(get_redis().set(name=f"lock:{key}", value="1", nx=True, ex=ttl_seconds))
    except Exception:
        # Graceful in-memory fallback for local standalone execution without Redis
        existing_expire = _in_memory_locks.get(key)
        if existing_expire and existing_expire > now:
            return False
        _in_memory_locks[key] = now + ttl_seconds
        return True


def release_lock(key: str) -> None:
    try:
        get_redis().delete(f"lock:{key}")
    except Exception:
        _in_memory_locks.pop(key, None)
