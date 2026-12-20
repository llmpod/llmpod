"""Redis 熔断降级单测：breaker 状态机 + authn 回源 + 限流 fail-open。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from llmpod.apps.proxyserver import redis_guard
from llmpod.apps.proxyserver.limits import RateLimitError, RateLimiter
from llmpod.apps.proxyserver.redis_guard import RedisBreaker, reset_breaker


@pytest.fixture(autouse=True)
def _fresh_breaker():
    reset_breaker()
    yield
    reset_breaker()


class _DeadRedis:
    async def get(self, key):
        raise ConnectionError("redis down")

    async def incr(self, key):
        raise ConnectionError("redis down")

    async def incrby(self, key, n):
        raise ConnectionError("redis down")


class TestBreaker:
    def test_opens_after_threshold(self):
        b = RedisBreaker(failure_threshold=3, recovery_seconds=30)
        assert b.allow()
        b.record_failure()
        b.record_failure()
        assert b.allow()  # 未到阈值
        b.record_failure()
        assert not b.allow()  # open

    def test_recovery_half_open_then_close(self, monkeypatch):
        b = RedisBreaker(failure_threshold=1, recovery_seconds=0.01)
        b.record_failure()
        assert not b.allow()
        import time

        time.sleep(0.02)
        assert b.allow()  # half-open 放试探
        b.record_success()
        assert b.allow() and not b.open  # closed

    def test_half_open_failure_reopens(self, monkeypatch):
        import time

        b = RedisBreaker(failure_threshold=1, recovery_seconds=0.01)
        b.record_failure()
        time.sleep(0.02)
        assert b.allow()
        b.record_failure()  # 试探失败
        assert not b.allow()  # 回 open


async def test_authn_open_bypasses_cache_direct_pg(monkeypatch):
    """breaker open → guarded_get 返回 _BYPASS（调用方跳缓存直查 PG）。"""
    b = RedisBreaker(failure_threshold=1, recovery_seconds=30)
    b.record_failure()  # 直接置 open
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: b)
    out = await redis_guard.guarded_redis_get(_DeadRedis(), "k")
    assert out is redis_guard._BYPASS


async def test_authn_failure_counts_and_raises(monkeypatch):
    """Redis 故障 → 计失败并上抛（authn 调用方回源 PG）。"""
    b = RedisBreaker(failure_threshold=5, recovery_seconds=30)
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: b)
    with pytest.raises(ConnectionError):
        await redis_guard.guarded_redis_get(_DeadRedis(), "k")
    with pytest.raises(ConnectionError):
        await redis_guard.guarded_redis_get(_DeadRedis(), "k")


async def test_rate_limiter_fail_open_when_open(monkeypatch):
    """breaker open → check 直接放行（不触 Redis）。"""
    b = RedisBreaker(failure_threshold=1, recovery_seconds=30)
    b.record_failure()
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: b)
    limiter = RateLimiter(_DeadRedis())
    await limiter.check(key_id=1, rpm_limit=10, tpm_limit=100, est_tokens=5)  # 不抛即放行


async def test_rate_limiter_fail_open_on_error_default(monkeypatch):
    """Redis 抛错 + 默认 fail_mode=open → 放行（不再 500），且异常计入熔断。"""
    b = RedisBreaker(failure_threshold=2, recovery_seconds=30)
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: b)
    limiter = RateLimiter(_DeadRedis())
    await limiter.check(key_id=1, rpm_limit=10, tpm_limit=100, est_tokens=5)
    b.record_failure()  # 阈值 2：上面那次 + 这次 → open（证明失败确实被计数）
    assert not b.allow()


async def test_rate_limiter_closed_mode_keeps_failing(monkeypatch):
    """redis_fail_mode=closed → Redis 异常维持上抛（运营显式选择硬失败）。"""
    from llmpod.config.settings import settings

    b = RedisBreaker(failure_threshold=99, recovery_seconds=30)
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: b)
    monkeypatch.setattr(settings, "redis_fail_mode", "closed")
    limiter = RateLimiter(_DeadRedis())
    with pytest.raises(ConnectionError):
        await limiter.check(key_id=1, rpm_limit=10, tpm_limit=100, est_tokens=5)


async def test_rate_limit_rejection_not_counted_as_failure(monkeypatch):
    """业务拒绝（RateLimitError）不是 Redis 故障，不进熔断计数。"""

    class _LimitedRedis:
        async def incrby(self, key, n):
            return 999  # 已超限

        async def incr(self, key):
            return 1

        async def expire(self, key, ttl):
            return True

        async def get(self, key):
            return None

    b = RedisBreaker(failure_threshold=1, recovery_seconds=30)
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: b)
    limiter = RateLimiter(_LimitedRedis())
    with pytest.raises(RateLimitError):
        await limiter.check(key_id=1, rpm_limit=None, tpm_limit=100, est_tokens=5)
    assert b.allow()  # 未 open


async def test_pool_waits_for_a_slot_and_times_out_if_still_full(monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    from llmpod.config.settings import Settings
    from llmpod.db import redis

    monkeypatch.setattr(redis, "redis_pool", None)
    monkeypatch.setattr(redis, "_redis_client", None)
    monkeypatch.setattr(redis.aioredis.Redis, "ping", AsyncMock(return_value=True))
    await redis.init_redis(Settings(redis_max_connections=1))
    pool = redis.redis_pool
    monkeypatch.setattr(pool, "ensure_connection", AsyncMock())
    try:
        first = await pool.get_connection()
        waiting = asyncio.create_task(pool.get_connection())
        await asyncio.sleep(0)
        assert not waiting.done()
        await pool.release(first)
        second = await asyncio.wait_for(waiting, 2)
        assert second is first
        assert pool.timeout == 1.0
        pool.timeout = 0.01
        with pytest.raises(RedisConnectionError):
            await pool.get_connection()
        await pool.release(second)
    finally:
        await redis.close_redis()


async def test_shared_get_detaches_before_lookup_and_survives_reader_cancellation():
    started, resume = asyncio.Event(), asyncio.Event()

    class Redis:
        calls = 0
        value = "active"

        async def get(self, key):
            self.calls += 1
            value = self.value
            if self.calls == 1:
                started.set()
                await resume.wait()
            return value

    redis = Redis()
    readers = [asyncio.create_task(redis_guard.guarded_redis_get(redis, "key")) for _ in range(20)]
    await asyncio.wait_for(started.wait(), timeout=2)
    readers[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await readers[0]
    try:
        redis.value = None  # 管理端已撤销，旧读还没返回
        assert await asyncio.wait_for(redis_guard.guarded_redis_get(redis, "key"), timeout=2) is None
    finally:
        resume.set()
    assert await asyncio.gather(*readers[1:]) == ["active"] * 19
    assert redis.calls == 2


async def test_auth_reads_are_grouped_by_client_and_key():
    class Redis:
        def __init__(self):
            self.calls = []

        async def get(self, key):
            self.calls.append(("get", key))
            return self, key

        async def mget(self, keys):
            self.calls.append(("mget", keys))
            return [(self, key) for key in keys]

    a, b = Redis(), Redis()
    pairs = [(a, "first"), (b, "first"), (a, "second"), (a, "first"), (b, "first")]
    assert await asyncio.gather(*(redis_guard.guarded_redis_get(*pair) for pair in pairs)) == pairs
    assert a.calls == [("mget", ["first", "second"])]
    assert b.calls == [("get", "first")]


async def test_full_batches_dispatch_without_waiting_and_count_distinct_keys(monkeypatch):
    monkeypatch.setattr(redis_guard, "_READ_DELAY", 60)
    redis = Mock()
    redis.mget = AsyncMock(side_effect=lambda keys: keys)
    keys = [str(i) for i in range(256)]
    requested = ["0"] * 20 + keys
    reads = asyncio.gather(*(redis_guard.guarded_redis_get(redis, key) for key in requested))
    assert await asyncio.wait_for(reads, timeout=2) == requested
    assert [call.args[0] for call in redis.mget.await_args_list] == [keys[:128], keys[128:]]
    assert not redis_guard.get_breaker().pending_reads


async def test_inflight_mget_is_not_reused_and_cancelled_key_does_not_shift_values():
    started, resume = asyncio.Event(), asyncio.Event()

    class Redis:
        async def mget(self, keys):
            assert keys == ["a", "b", "c"]
            started.set()
            await resume.wait()
            return [b"old", b"cancelled", None]

        async def get(self, key):
            return b"new"

    redis = Redis()
    tasks = [asyncio.create_task(redis_guard.guarded_redis_get(redis, key)) for key in ("a", "b", "c", "a")]
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        tasks[1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[1]
        assert await asyncio.wait_for(redis_guard.guarded_redis_get(redis, "a"), timeout=2) == b"new"
    finally:
        resume.set()
    assert await asyncio.gather(tasks[0], tasks[2], tasks[3]) == [b"old", None, b"old"]


@pytest.mark.parametrize("dispatched", [False, True])
async def test_cancelling_all_readers_releases_timer_or_inflight_batch(monkeypatch, dispatched):
    started, stopped = asyncio.Event(), asyncio.Event()

    class Redis:
        async def mget(self, keys):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    if not dispatched:
        monkeypatch.setattr(redis_guard, "_READ_DELAY", 60)
    redis = Redis()
    breaker = redis_guard.get_breaker()
    tasks = [asyncio.create_task(redis_guard.guarded_redis_get(redis, key)) for key in ("a", "b")]
    await asyncio.sleep(0)
    batch = next(iter(breaker.pending_reads.values()))
    if dispatched:
        await asyncio.wait_for(started.wait(), timeout=2)
    for task in tasks:
        task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(exc, asyncio.CancelledError) for exc in results)
    if dispatched:
        await asyncio.wait_for(stopped.wait(), timeout=2)
    assert started.is_set() is dispatched
    assert not breaker.pending_reads and batch.timer.cancelled()
    assert not batch.readers and breaker._failures == 0


async def test_mget_counts_one_failure_or_success_for_all_readers(monkeypatch):
    breaker = RedisBreaker(failure_threshold=2, recovery_seconds=30)
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: breaker)
    success = Mock(wraps=breaker.record_success)
    monkeypatch.setattr(breaker, "record_success", success)
    redis = Mock()
    redis.mget = AsyncMock(side_effect=[ConnectionError("redis down"), ["ok", None]])
    keys = ["a", "b", "a", "b"]
    errors = await asyncio.gather(*(redis_guard.guarded_redis_get(redis, k) for k in keys), return_exceptions=True)
    assert all(isinstance(exc, ConnectionError) for exc in errors)
    assert breaker._failures == 1 and not breaker.open
    assert await asyncio.gather(*(redis_guard.guarded_redis_get(redis, k) for k in keys)) == ["ok", None] * 2
    success.assert_called_once_with()
    assert breaker._failures == 0


async def test_shared_get_counts_one_redis_failure(monkeypatch):
    breaker = RedisBreaker(failure_threshold=2, recovery_seconds=30)
    monkeypatch.setattr(redis_guard, "get_breaker", lambda: breaker)
    redis = _DeadRedis()
    results = await asyncio.gather(
        *(redis_guard.guarded_redis_get(redis, "key") for _ in range(8)), return_exceptions=True
    )
    assert all(isinstance(result, ConnectionError) for result in results)
    assert not breaker.open
    with pytest.raises(ConnectionError):
        await redis_guard.guarded_redis_get(redis, "key")
    assert breaker.open
