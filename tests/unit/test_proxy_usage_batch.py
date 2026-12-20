"""并发用量回填的批次边界、确认时序及预占保护。"""

import asyncio
from types import SimpleNamespace

import pytest

from llmpod.apps.proxyserver import inference_handler, limits
from llmpod.apps.proxyserver.inference_handler import settle_usage
from llmpod.apps.proxyserver.limits import ReservedUsage
from tests.integration._fakes import FakeRedis, _FakePipe


class _Pipe(_FakePipe):
    async def execute(self):
        self._r.calls.append(self._ops.copy())
        if len(self._r.calls) == 1:
            self._r.started.set()
            await self._r.resume.wait()
        if self._r.fail_before_write:
            raise TimeoutError("not sent")
        result = await super().execute()
        if self._r.lose_reply:
            raise ConnectionError("reply lost")
        return result


class _Redis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.started, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.lose_reply = False
        self.fail_before_write = False
        self.calls = []

    def pipeline(self, transaction=True):
        assert transaction is False
        return _Pipe(self)


def _settle(redis, tokens, *, key=1, model="m", reserved=None):
    return settle_usage(redis, SimpleNamespace(key_id=key), model, {"total_tokens": tokens}, reserved)


async def test_one_pipeline_for_simultaneous_usage_and_original_minute(monkeypatch):
    redis = _Redis()
    times = iter([119.99] * 64 + [120.0])
    monkeypatch.setattr(limits, "time", SimpleNamespace(time=lambda: next(times)))
    await asyncio.gather(*(_settle(redis, i, reserved=ReservedUsage()) for i in range(1, 66)))
    total = sum(range(1, 65))
    assert len(redis.calls) == 2
    assert redis.calls[0] == [
        ("incrby", "llmpod:rl:1:1:tpm", total),
        ("expire", "llmpod:rl:1:1:tpm", 120),
        ("incrby", "llmpod:quota:key:1", total),
        ("incrby", "llmpod:quota:keymodel:1:m", total),
        ("incrby", "llmpod:quota:model:m", total),
    ]
    assert redis.store["llmpod:rl:1:2:tpm"] == "65"
    assert redis.store["llmpod:quota:key:1"] == str(total + 65)


async def test_usage_separates_redis_clients_keys_and_models():
    a, b = _Redis(), _Redis()
    await asyncio.gather(_settle(a, 1), _settle(a, 2, key=2), _settle(a, 4, model="n"), _settle(b, 8))
    assert (len(a.calls), len(b.calls)) == (1, 1)
    assert len(a.calls[0]) == 15
    assert a.store["llmpod:quota:key:1"] == "5"
    assert a.store["llmpod:quota:model:m"] == "3"
    assert b.store["llmpod:quota:keymodel:1:m"] == "8"


async def test_usage_waits_for_reply_survives_cancellation_and_detaches_before_sending():
    redis = _Redis()
    redis.resume.clear()
    first, second = [asyncio.create_task(_settle(redis, i)) for i in (1, 2)]
    try:
        await asyncio.wait_for(redis.started.wait(), 2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await asyncio.wait_for(_settle(redis, 4), 2)
        assert not second.done()
        assert redis.store["llmpod:quota:key:1"] == "4"
    finally:
        redis.resume.set()
    await second
    assert len(redis.calls) == 2
    assert redis.store["llmpod:quota:key:1"] == "7"


async def test_lost_reply_is_not_retried_and_all_requests_are_logged(caplog):
    redis = _Redis()
    redis.lose_reply = True
    await asyncio.gather(*(_settle(redis, i, reserved=ReservedUsage(f"r-{i}")) for i in (1, 2)))
    assert len(redis.calls) == 1
    assert "request_id=r-1" in caplog.text and "request_id=r-2" in caplog.text
    redis.lose_reply = False
    await _settle(redis, 4)
    assert redis.store["llmpod:quota:key:1"] == "7"


async def test_failure_still_logged_when_all_requests_are_cancelled(caplog):
    redis = _Redis()
    redis.lose_reply = True
    redis.resume.clear()
    requests = [asyncio.create_task(_settle(redis, i)) for i in (1, 2)]
    await asyncio.wait_for(redis.started.wait(), 2)
    for task in requests:
        task.cancel()
    await asyncio.gather(*requests, return_exceptions=True)
    redis.resume.set()
    await limits.drain_usage_writes()
    assert "usage settle failed (totals={(1, 'm'): 3})" in caplog.text
    assert redis.store["llmpod:quota:key:1"] == "3"


@pytest.mark.parametrize("lose_reply", [True, False])
async def test_prepaid_usage_is_separate_and_released_only_after_confirmation(lose_reply):
    redis = _Redis()
    key = "llmpod:quota:key:1"
    await redis.set(key, 10)
    reserved = ReservedUsage()
    reserved.add(key, 10)
    redis.lose_reply = lose_reply
    await asyncio.gather(_settle(redis, 3, reserved=reserved), _settle(redis, 4))
    assert len(redis.calls) == 2
    assert reserved.reserved_any is lose_reply
    assert redis.store[key] == ("17" if lose_reply else "7")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure, expected", [("before", "10"), ("lost", "15"), (None, "5")])
async def test_request_cleanup_only_returns_confirmed_usage(stream, failure, expected):
    redis = _Redis()
    redis.fail_before_write = failure == "before"
    redis.lose_reply = failure == "lost"
    key = limits.quota_key(1)
    await redis.set(key, 10)
    reserved = ReservedUsage("req")
    reserved.add(key, 10)
    await _settle(redis, 5, reserved=reserved)
    if stream:

        async def body():
            yield b"done"

        response = inference_handler._StreamCloseGuard(body())
        inference_handler._attach_stream_close(response, None, reserved, redis, "chat", "req", {"exited": True})
        await response._finalize()
    else:
        await inference_handler._release_if_unsettled(None, reserved, redis, None, "chat", None, "req")
    assert redis.store[key] == expected
    assert len(redis.calls) == 1


async def test_cancelled_write_keeps_reservation_until_reconciled(caplog):
    redis = _Redis()
    redis.resume.clear()
    key = limits.quota_key(1)
    await redis.set(key, 10)
    reserved = ReservedUsage("cancel")
    reserved.add(key, 10)
    task = asyncio.create_task(_settle(redis, 5, reserved=reserved))
    await asyncio.wait_for(redis.started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await reserved.release(redis)
    assert reserved.reserved_any and redis.store[key] == "10"
    assert "request_id=cancel" in caplog.text


async def test_cancel_between_two_refunds_cannot_subtract_the_first_twice(monkeypatch):
    redis = _Redis()
    first = limits.quota_key(1)
    second = limits.quota_keymodel_key(1, "m")
    reserved = ReservedUsage("refund")
    for key in (first, second):
        await redis.set(key, 10)
        reserved.add(key, 10)

    started = asyncio.Event()
    resume = asyncio.Event()
    incrby = redis.incrby

    async def pause_refund(key, amount):
        if key == second and amount < 0:
            started.set()
            await resume.wait()
        return await incrby(key, amount)

    monkeypatch.setattr(redis, "incrby", pause_refund)
    task = asyncio.create_task(_settle(redis, 5, reserved=reserved))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await reserved.release(redis)
    assert redis.store[first] == redis.store[second] == "5"


async def test_disjoint_keys_share_bounded_pipelines_with_separate_totals():
    redis = _Redis()
    count = limits._USAGE_BATCH_LIMIT * 2 + 5
    await asyncio.gather(*(_settle(redis, key, key=key) for key in range(1, count + 1)))
    assert sorted(map(len, redis.calls)) == [25, 320, 320]
    for key in range(1, count + 1):
        assert redis.store[f"llmpod:quota:key:{key}"] == str(key)
        assert redis.store[f"llmpod:quota:keymodel:{key}:m"] == str(key)
    assert redis.store["llmpod:quota:model:m"] == str(count * (count + 1) // 2)
