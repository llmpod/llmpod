"""Shared inference connection budgets and streaming response ownership."""

import asyncio
from collections import Counter
from contextlib import aclosing

import httpx
import pytest

from llmpod.core.engine_http import EngineHTTPClient

URL = "http://engine.test/v1/chat/completions"


def _client(capacity, pool=0):
    return EngineHTTPClient(capacity=capacity, timeout=httpx.Timeout(10, pool=pool), trust_env=False)


@pytest.fixture
def sends(monkeypatch):
    calls = []

    async def send(client, request, *, stream=False, **kwargs):
        calls.append(client)
        if stream:
            return httpx.Response(200, request=request, stream=httpx.ByteStream(b"chunk"))
        return httpx.Response(200, request=request, content=b"ok")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    return calls


@pytest.mark.parametrize("capacity", [0, -1])
def test_capacity_must_be_positive(capacity):
    with pytest.raises(ValueError):
        _client(capacity)


@pytest.mark.parametrize("context_manager", [False, True])
async def test_shards_share_one_exact_connection_and_keepalive_budget(sends, context_manager):
    client = _client(65)
    async with client if context_manager else aclosing(client):
        responses = [await client.send(httpx.Request("POST", URL), stream=True) for _ in range(65)]
        try:
            counts = Counter(sends)
            assert len(counts) == len(client.capacities) > 1
            assert max(counts.values()) - min(counts.values()) <= 1
            assert sum(client.capacities) == 65
            for shard, active in counts.items():
                pool = shard._transport._pool
                assert pool._max_connections == pool._max_keepalive_connections == active
                assert not shard.trust_env
                assert shard.timeout == client.timeout
            with pytest.raises(httpx.PoolTimeout):
                await client.get(URL)
            assert len(sends) == 65
            await responses[-1].aclose()
            assert (await client.get(URL)).content == b"ok"
            assert sends[-1] is sends[-2]
        finally:
            await asyncio.gather(*(response.aclose() for response in responses))

    assert all(shard.is_closed for shard in sends)
    with pytest.raises(RuntimeError):
        await client.get(URL)


async def test_response_holds_slot_until_consumed_or_closed(sends):
    async with _client(1, pool=1) as client:
        async with client.stream("POST", URL) as response:
            with pytest.raises(httpx.PoolTimeout) as error:
                await client.get(URL, timeout=httpx.Timeout(10, pool=0))
            assert error.value.request.url == URL
            assert len(sends) == 1
            assert await response.aread() == b"chunk"
            assert (await client.get(URL)).content == b"ok"
        # Leaving the context after aread() must not add a second free slot.
        async with client.stream("POST", URL):
            with pytest.raises(httpx.PoolTimeout):
                await client.send(httpx.Request("GET", URL, extensions={"timeout": {"pool": 0}}))
        assert (await client.get(URL)).content == b"ok"


async def test_waiter_cancellation_does_not_steal_a_slot(sends):
    async with _client(1, pool=None) as client:
        async with client.stream("POST", URL):
            cancelled = asyncio.create_task(client.get(URL))
            waiting = asyncio.create_task(client.get(URL))
            await asyncio.sleep(0)
            assert not waiting.done() and len(sends) == 1
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
        assert (await asyncio.wait_for(waiting, timeout=1)).content == b"ok"
        assert len(sends) == 2


async def test_send_failure_and_inflight_cancellation_return_slot(monkeypatch):
    entered = asyncio.Event()

    async def send(client, request, **kwargs):
        if request.url.path == "/fail":
            raise httpx.ConnectError("unavailable")
        if request.url.path == "/slow":
            entered.set()
            await asyncio.Event().wait()
        return httpx.Response(200, request=request, content=b"ok")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with _client(1) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("http://engine.test/fail")
        task = asyncio.create_task(client.get("http://engine.test/slow"))
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await client.get(URL)).content == b"ok"


async def test_stream_close_error_returns_slot(monkeypatch):
    class BrokenStream(httpx.AsyncByteStream):
        async def aclose(self):
            raise httpx.ReadError("close failed")

    async def send(client, request, *, stream=False, **kwargs):
        if stream:
            return httpx.Response(200, request=request, stream=BrokenStream())
        return httpx.Response(200, request=request, content=b"ok")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with _client(1) as client:
        response = await client.send(httpx.Request("POST", URL), stream=True)
        with pytest.raises(httpx.ReadError):
            await response.aclose()
        assert (await client.get(URL)).content == b"ok"
