"""Shared inference connection budgets and streaming response ownership."""

import asyncio
from collections import Counter
from contextlib import aclosing

import httpcore
import httpx
import pytest

from llmpod.core.engine_http import EngineHTTPClient, _HTTPXStream

URL = "http://engine.test/v1/chat/completions"


def _client(capacity, pool=0):
    return EngineHTTPClient(capacity=capacity, timeout=httpx.Timeout(10, pool=pool), trust_env=False)


@pytest.fixture
def sends(monkeypatch):
    calls = []

    async def send(client, request, *, stream=False, **kwargs):
        calls.append(client)
        # The pool can request streamed headers even for a buffered call.
        if request.method == "POST":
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
        if request.method == "POST":
            return httpx.Response(200, request=request, stream=BrokenStream())
        return httpx.Response(200, request=request, content=b"ok")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with _client(1) as client:
        response = await client.send(httpx.Request("POST", URL), stream=True)
        with pytest.raises(httpx.ReadError):
            await response.aclose()
        assert (await client.get(URL)).content == b"ok"


@pytest.mark.parametrize(
    "mode",
    [
        "early",
        "eof",
        "buffered",
        "receive_response_headers",
        "receive_response_body",
        "error_receive_response_headers",
        "error_receive_response_body",
    ],
)
async def test_httpx_close_returns_connection_before_propagating_repeated_cancel(mode):
    """Use the real HTTPX and httpcore pools, pausing only the HTTP/1.1 close."""
    reading = asyncio.Event()
    closing, resume = asyncio.Event(), asyncio.Event()
    raw = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 14\r\n\r\ndata: [DONE]\n\n"

    async def trace(event, info):
        if event == f"http11.{mode.removeprefix('error_')}.started":
            if mode.startswith("error_"):
                # A failed read can enter httpcore's close shield before
                # the caller receives even the first cancellation.
                raise httpcore.ReadError("engine disconnected")
            reading.set()
            await asyncio.Event().wait()
        if event == "http11.response_closed.started":
            closing.set()
            await resume.wait()

    async with _client(1, pool=0.1) as client:
        pool = client._transport._pool
        pool._network_backend = httpcore.AsyncMockBackend([raw])

        async def consume():
            if mode == "buffered":
                await client.get(URL, extensions={"trace": trace})
                return
            async with client.stream("GET", URL, extensions={"trace": trace}) as response:
                if mode != "early":
                    await response.aread()

        task = asyncio.create_task(consume())
        try:
            if mode.startswith("receive_"):
                await asyncio.wait_for(reading.wait(), 1)
                task.cancel()
            await asyncio.wait_for(closing.wait(), 1)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
            held_during_close = client._busy == [1] and not task.done()
        finally:
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
        assert held_during_close
        assert client._busy == [0] and not pool._requests
        assert all(conn.is_idle() or conn.is_closed() for conn in pool.connections)
        assert (await client.get(URL)).content == b"data: [DONE]\n\n"


async def test_cancellation_racing_with_httpx_headers_closes_unclaimed_response():
    raw = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\nok"

    async def trace(event, info):
        if event == "http11.receive_response_headers.complete":
            waiter.cancel()

    async with _client(1, pool=0.1) as client:
        pool = client._transport._pool
        pool._network_backend = httpcore.AsyncMockBackend([raw])
        req = client.build_request("GET", URL, extensions={"trace": trace})
        waiter = asyncio.create_task(client.send(req, stream=True))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiter, 1)
        assert client._busy == [0] and not pool._requests
        assert (await client.get(URL)).content == b"ok"


async def test_httpx_ready_chunks_obey_backpressure_and_yield_during_bursts():
    reads, turns = [], []

    class ReadyStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(64):
                reads.append(i)
                yield bytes([i])

    chunks = aiter(_HTTPXStream(ReadyStream()))
    assert await anext(chunks) == b"\x00"
    await asyncio.sleep(0)
    assert reads == [0]  # A stalled consumer must not start another read.
    asyncio.get_running_loop().call_soon(lambda: turns.append(len(reads)))
    assert b"".join([chunk async for chunk in chunks]) == bytes(range(1, 64))
    assert turns and 1 < turns[0] <= 16


async def test_httpx_ready_chunk_honors_cancellation_during_read():
    raw = b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\nok"
    delivered = []

    async def trace(event, info):
        if event == "http11.receive_response_body.started":
            consumer.cancel()

    async with _client(1, pool=0.1) as client:
        pool = client._transport._pool
        pool._network_backend = httpcore.AsyncMockBackend([raw])

        async def consume():
            async with client.stream("GET", URL, extensions={"trace": trace}) as response:
                async for chunk in response.aiter_raw():
                    delivered.append(chunk)

        consumer = asyncio.create_task(consume())
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(consumer, 1)
        assert not delivered and not pool._requests and client._busy == [0]
        assert (await client.get(URL)).content == b"ok"


async def test_httpx_ready_chunks_respect_custom_task_factory():
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    created = []

    def factory(loop, coro, **kwargs):
        task = asyncio.Task(coro, loop=loop, **kwargs)
        created.append(task)
        return task

    loop.set_task_factory(factory)
    try:
        stream = _HTTPXStream(httpx.ByteStream(b"ok"))
        assert [chunk async for chunk in stream] == [b"ok"]
        assert len(created) == 2  # Read and EOF both use the installed factory.
    finally:
        loop.set_task_factory(previous)


@pytest.mark.parametrize("status", [200, 429, 503])
async def test_buffered_pool_caps_only_error_bodies_and_releases_slot(status):
    payload = b"x" * 65536
    raw = (
        f"HTTP/1.1 {status} Test\r\nConnection: close\r\nRetry-After: 12\r\nContent-Length: {len(payload)}\r\n\r\n"
    ).encode() + payload
    async with _client(1) as client:
        client._transport._pool._network_backend = httpcore.AsyncMockBackend([raw])
        response = await client.get(URL)
        assert response.status_code == status and response.headers["retry-after"] == "12"
        assert response.content == (payload if status == 200 else payload[:16384])
        assert response.is_closed and client._busy == [0]
        assert (await client.get(URL)).status_code == status
