"""Locks keep working when Redis is not running, without waiting for it each time."""
import redis

from app.ingestion import idempotency


class _NoRedis:
    def __init__(self):
        self.calls = 0

    def set(self, **_):
        self.calls += 1
        raise redis.ConnectionError

    def delete(self, *_):
        self.calls += 1
        raise redis.ConnectionError


def test_missing_redis_is_tried_once_and_locks_still_hold(monkeypatch):
    client = _NoRedis()
    monkeypatch.setattr(idempotency, "get_redis", lambda: client)
    monkeypatch.setattr(idempotency, "_redis_down_until", 0.0)

    assert idempotency.acquire_lock("case_1")
    assert not idempotency.acquire_lock("case_1")
    assert idempotency.acquire_lock("case_2")
    idempotency.release_lock("case_1")
    assert idempotency.acquire_lock("case_1")
    assert client.calls == 1

    for key in ("case_1", "case_2"):
        idempotency.release_lock(key)
