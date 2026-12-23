"""Wire tests run real HTTP, a binary WebSocket and the two h2 state machines."""

import asyncio
from contextlib import asynccontextmanager
import gzip
import socket
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpcore
import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from h2.events import DataReceived, RequestReceived, ResponseReceived, StreamEnded
from h2.exceptions import TooManyStreamsError
from h2.settings import SettingCodes
from pydantic import ValidationError

from llmpod.apps.node.engine_proxy import ControlAdapter, DataLink, EngineProxyService
from llmpod.apps.proxyserver import data_tunnel
from llmpod.apps.proxyserver.data_tunnel import DataTunnels
from llmpod.apps.proxyserver.inference_handler import _failure_counts_toward_cooldown
from llmpod.apps.proxyserver.routing.selector import EndpointSelector
from llmpod.apps.proxyserver.snapshot import EngineTarget, RouteTarget
from llmpod.config.settings import Settings
from llmpod.core.engine_http import EngineHTTPClient
from llmpod.tunnel.h2_session import (
    FRAME_SIZE,
    MAX_STREAMS,
    PROBE_SLOTS,
    WINDOW,
    Session,
    Stream,
    TunnelBusy,
    TunnelDisconnected,
    Unavailable,
)
from llmpod.tunnel.schemas.engine import EngineRequest
from llmpod.tunnel.schemas.system import DATA_TUNNEL_VERSION
from llmpod.utils.docker_naming import LABEL_ENGINE_PORT, LABEL_NODE_ID, LABEL_MANAGED, LABEL_INSTANCE_ID


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, lifespan="off", log_level="error", ws="websockets-sansio")
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await until(lambda: server.started)
            yield sock.getsockname()[1]
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


async def until(predicate):
    async with asyncio.timeout(6):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("waiting_for_body", [False, True])
async def test_session_disconnect_does_not_recancel_worker_returning_http_connection(waiting_for_body):
    waiting = asyncio.Event()
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n"

    class StalledStream(httpcore.AsyncMockStream):
        async def read(self, *args, **kwargs):
            if not waiting.is_set():
                if waiting_for_body and self._buffer:
                    return await super().read(*args, **kwargs)
                waiting.set()
                await asyncio.Event().wait()
            return await super().read(*args, **kwargs)

    class Backend(httpcore.AsyncMockBackend):
        async def connect_tcp(self, *args, **kwargs):
            if not waiting.is_set():
                return StalledStream([head] if waiting_for_body else [])
            return httpcore.AsyncMockStream([head + b"ok"])

    url = "http://engine.test/health"
    async with EngineHTTPClient(capacity=1, timeout=httpx.Timeout(2, pool=0.1), trust_env=False) as client:
        pool = client._transport._pool
        pool._network_backend = Backend([])
        session = Session(asyncio.Event().wait, AsyncMock(), handler=AsyncMock())
        reader = asyncio.create_task(session.run())
        stream = session.streams[1] = Stream(session, 1)
        session._spawn(stream, lambda: client.get(url), server=True)
        try:
            await asyncio.wait_for(waiting.wait(), 1)
        finally:
            session.close()
            await asyncio.wait_for(asyncio.gather(reader, return_exceptions=True), 1)
        assert stream.worker.cancelled() and stream.worker.cancelling() == 1
        assert client._busy == [0] and not pool._requests
        assert all(conn.is_idle() or conn.is_closed() for conn in pool.connections)
        assert (await client.get(url)).content == b"ok"


async def test_repeated_reader_cancel_does_not_interrupt_worker_cleanup():
    started, closing, resume, returned = (asyncio.Event() for _ in range(4))

    async def worker():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closing.set()
            await resume.wait()
            returned.set()

    session = Session(asyncio.Event().wait, AsyncMock(), handler=AsyncMock())
    reader = asyncio.create_task(session.run())
    stream = session.streams[1] = Stream(session, 1)
    session._spawn(stream, worker, server=True)
    try:
        await asyncio.wait_for(started.wait(), 1)
        session.close()
        await asyncio.wait_for(closing.wait(), 1)
        reader.cancel()
        await asyncio.sleep(0)
        assert not reader.done()
    finally:
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(reader, 1)
    assert returned.is_set() and not session.tasks and not session.streams


def _h2_pair(limit):
    """Use the two production connection types without starting WS readers or writers."""
    client = Session(AsyncMock(), AsyncMock()).conn
    server = Session(AsyncMock(), AsyncMock(), handler=AsyncMock()).conn
    client.initiate_connection()
    server.initiate_connection()
    server.update_settings({SettingCodes.MAX_CONCURRENT_STREAMS: limit})
    server.receive_data(client.data_to_send())
    client.receive_data(server.data_to_send())
    server.receive_data(client.data_to_send())
    assert client.remote_settings.max_concurrent_streams == server.local_settings.max_concurrent_streams == limit
    return client, server


def _open_request(client, sid):
    headers = [(b":method", b"POST"), (b":scheme", b"http"), (b":authority", b"engine"), (b":path", b"/v1/chat")]
    client.send_headers(sid, headers, end_stream=True)


def test_tunnel_connection_public_counts_exclude_closed_streams():
    client, server = _h2_pair(8)
    _open_request(client, 1)
    _open_request(client, 3)
    server.receive_data(client.data_to_send())
    server.send_headers(1, [(b":status", b"204")], end_stream=True)
    client.receive_data(server.data_to_send())
    # Stream 3 is half-closed and still counts. Stream 1 has ended on both sides.
    assert client.open_outbound_streams == server.open_inbound_streams == 1
    assert client.open_inbound_streams == server.open_outbound_streams == 0


def test_tunnel_connection_prunes_closed_streams_within_64_admissions():
    client, server = _h2_pair(MAX_STREAMS)
    # Reading a public counter would itself prune the stream table.
    for _ in range(3):
        first = client.get_next_available_stream_id()
        for _ in range(64):
            sid = client.get_next_available_stream_id()
            _open_request(client, sid)
            server.receive_data(client.data_to_send())
            server.send_headers(sid, [(b":status", b"204")], end_stream=True)
            client.receive_data(server.data_to_send())
            assert max(len(client.streams), len(server.streams)) <= 64
        assert first not in client.streams and first not in server.streams


def test_tunnel_connection_reuses_capacity_after_close_and_reset():
    client, server = _h2_pair(3)
    for sid in (1, 3, 5):
        _open_request(client, sid)
    server.receive_data(client.data_to_send())
    with pytest.raises(TooManyStreamsError):
        _open_request(client, 7)
    assert client.open_inbound_streams == 0  # The failed admission must restore exact public counters.

    # At capacity neither peer may reject based on stale closed entries.
    server.send_headers(1, [(b":status", b"204")], end_stream=True)
    client.receive_data(server.data_to_send())
    _open_request(client, 7)
    server.receive_data(client.data_to_send())
    # The peer receives RST_STREAM and the next HEADERS in a single WS message.
    client.reset_stream(3)
    _open_request(client, 9)
    server.receive_data(client.data_to_send())
    assert client.open_outbound_streams == server.open_inbound_streams == 3
    with pytest.raises(TooManyStreamsError):
        _open_request(client, 11)


def test_tunnel_connection_honors_lower_settings_before_next_admission():
    client, server = _h2_pair(8)
    for sid in (1, 3, 5):
        _open_request(client, sid)
    server.receive_data(client.data_to_send())
    server.update_settings({SettingCodes.MAX_CONCURRENT_STREAMS: 2})
    client.receive_data(server.data_to_send())
    server.receive_data(client.data_to_send())

    # Existing requests may finish. No new request fits until fewer than two remain.
    for sid in (1, 3):
        with pytest.raises(TooManyStreamsError):
            _open_request(client, 7)
        server.reset_stream(sid)
        client.receive_data(server.data_to_send())
    _open_request(client, 7)
    server.receive_data(client.data_to_send())
    assert client.open_outbound_streams == server.open_inbound_streams == 2


@pytest.mark.parametrize("outcome", ["success", "error", "cancel"])
async def test_shared_writer_isolates_waiter_cancellation_and_reports_result(outcome):
    started = asyncio.Event()
    resume = asyncio.Event()
    written = []

    async def write(data):
        started.set()
        await resume.wait()
        if outcome == "error":
            raise OSError("write failed")
        written.append(data)

    session = Session(AsyncMock(), write)
    session.conn.initiate_connection()
    first = asyncio.create_task(session.flush())
    await asyncio.wait_for(started.wait(), 1)
    session.conn.ping(b"abcdefgh")
    others = [asyncio.create_task(session.flush()) for _ in range(3)]
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not session.writer.done()
    if outcome == "cancel":
        session.writer.cancel()
    resume.set()
    results = await asyncio.wait_for(asyncio.gather(*others, return_exceptions=True), 1)
    if outcome == "success":
        assert results == [None] * len(others)
        assert len(written) == 2 and written[1].endswith(b"abcdefgh")
    else:
        assert session.closed
        assert all(isinstance(exc, TunnelDisconnected) for exc in results)
        assert not any(task.cancelling() for task in others)
        if outcome == "error":
            assert all(isinstance(exc.__cause__, OSError) for exc in results)


async def test_drain_timeout_includes_a_blocked_settings_write():
    async def stalled_write(_):
        await asyncio.Event().wait()

    session = Session(AsyncMock(), stalled_write)
    session.conn, _ = _h2_pair(16)
    try:
        await asyncio.wait_for(session.drain(0.02), timeout=1)
        assert session.closed
    finally:
        await session._finish_workers()


async def test_blocked_writer_bounds_control_replies(monkeypatch):
    """When writes stall, unwindowed ACKs must not build an unbounded queue."""
    monkeypatch.setattr("llmpod.tunnel.h2_session.MAX_PENDING_CONTROL", 32)
    peer = Session(AsyncMock(), AsyncMock(), handler=AsyncMock()).conn
    peer.initiate_connection()
    incoming = asyncio.Queue()
    incoming.put_nowait(peer.data_to_send())
    blocked = asyncio.Event()

    async def write(data):
        peer.receive_data(data)
        if session.ready.is_set():
            blocked.set()
            await asyncio.Event().wait()

    session = Session(incoming.get, write)
    reader = asyncio.create_task(session.run())
    try:
        await asyncio.wait_for(blocked.wait(), 1)
        for _ in range(2):
            peer.ping(b"12345678")
            incoming.put_nowait(peer.data_to_send())
        with pytest.raises(TunnelDisconnected, match="控制帧积压"):
            await asyncio.wait_for(reader, 1)
    finally:
        session.close()
        await asyncio.gather(reader, return_exceptions=True)
    assert session.writer.done()


async def test_bidirectional_progress_with_bounded_buffers():
    """Full send buffers on both sides must not prevent either reader from draining."""
    to_node = asyncio.Queue(maxsize=4)
    to_proxy = asyncio.Queue(maxsize=4)
    release = asyncio.Event()
    waiting = 0

    async def respond(stream):
        nonlocal waiting
        async for _ in stream:
            pass
        waiting += 1
        await release.wait()
        await stream.start_response([(b":status", b"200")])
        await stream.send(httpx.ByteStream(b"y" * 64000))

    proxy = Session(to_proxy.get, to_node.put)
    node = Session(to_node.get, to_proxy.put, handler=respond)
    readers = [asyncio.create_task(s.run()) for s in (proxy, node)]

    async def send(size):
        request = httpx.Request("POST", "http://engine/v1/chat/completions", content=b"x" * size)
        response = await proxy.request(request, "i")
        assert await response.aread() == b"y" * 64000

    calls = []
    try:
        await asyncio.wait_for(proxy.ready.wait(), 3)
        calls.extend(asyncio.create_task(send(10)) for _ in range(64))
        await until(lambda: waiting == 64)
        release.set()
        calls.extend(asyncio.create_task(send(64000)) for _ in range(64))
        await asyncio.wait_for(asyncio.gather(*calls), timeout=5)
    finally:
        proxy.close()
        node.close()
        await asyncio.gather(*readers, *calls, return_exceptions=True)


async def test_probe_occupies_its_reserved_global_slot_across_nodes():
    active, probes = set(), set()
    first = Session(AsyncMock(), AsyncMock(), limit=8, active=active, active_probes=probes)
    second = Session(AsyncMock(), AsyncMock(), limit=8, active=active, active_probes=probes)
    sessions = [first, second]
    for session in sessions:
        session.conn, _ = _h2_pair(18)
        session.ready.set()

    probe = httpx.Request("GET", "http://engine/health")
    business = httpx.Request("POST", "http://engine/v1/chat/completions", content=b"{}")
    calls = []
    try:
        calls.append(asyncio.create_task(first.request(probe, "a", probe=True)))
        calls.extend(asyncio.create_task(second.request(business, "b")) for _ in range(7))
        await asyncio.sleep(0)
        assert len(active) == 8 and len(probes) == 1
        with pytest.raises(TunnelBusy):
            await asyncio.wait_for(first.request(probe, "a", probe=True), timeout=1)
        first.close()
        await first._finish_workers()
        assert not probes and len(active) == 7
        with pytest.raises(TunnelBusy):
            await asyncio.wait_for(second.request(business, "b"), timeout=1)
    finally:
        for session in sessions:
            session.close()
            await session._finish_workers()
        await asyncio.gather(*calls, return_exceptions=True)
    assert not active and not probes


@pytest.fixture
async def connected(monkeypatch, request):
    web = FastAPI()
    engine = FastAPI()
    if hasattr(request, "param"):
        monkeypatch.setenv("LLMPOD_TUNNEL_RESPONSE_WINDOW_MIB", str(request.param))
    hub = DataTunnels(Settings(node_token="shared", engine_probe_interval=1, engine_probe_failures=1))
    web.add_api_websocket_route("/ws/tunnel", hub.serve)
    monkeypatch.setattr(data_tunnel, "tunnel_state", AsyncMock(return_value=data_tunnel.TunnelState.ACTIVE))
    monkeypatch.setattr(data_tunnel, "get_redis", lambda: SimpleNamespace(set=AsyncMock()))
    cancelled = asyncio.Event()
    health = [200]
    seen = []

    @engine.get("/health")
    async def ready():
        return Response(status_code=health[0])

    @engine.get("/metrics")
    async def metrics():
        return Response("count 42")

    @engine.post("/v1/chat/completions")
    async def echo(request: Request):
        assert "authorization" not in request.headers
        body = await request.body()
        seen.append(len(body))
        if body == b"json":
            return Response(b'{"ok":true}', media_type="application/json")
        if body == b"compressed":
            return Response(
                gzip.compress(b'{"ok":true}'), media_type="application/json", headers={"Content-Encoding": "gzip"}
            )
        if body == b"slow-start":

            async def delayed():
                for frame in (b"first", b"second", b"third", b"[DONE]"):
                    await cancelled.wait()
                    cancelled.clear()
                    yield b"data: " + frame + b"\n\n"

            return StreamingResponse(delayed(), media_type="text/event-stream")
        if body == b"long":

            async def stream():
                try:
                    yield b"data: hello\n\n"
                    await asyncio.sleep(30)
                finally:
                    cancelled.set()

            return StreamingResponse(stream(), media_type="text/event-stream")
        return Response(body)

    target = EngineTarget("node", "instance", "tunnel", "http://192.0.2.1:9999/v1", "/health")
    hub.targets.add(target)
    async with serve(web) as port, serve(engine) as engine_port:
        labels = {
            LABEL_ENGINE_PORT: str(engine_port),
            LABEL_MANAGED: "true",
            LABEL_NODE_ID: "node",
            LABEL_INSTANCE_ID: "instance",
        }
        deployer = SimpleNamespace(list=AsyncMock(return_value=[SimpleNamespace(state="running", labels=labels)]))
        proxy = EngineProxyService(deployer, lambda: "node")
        link = DataLink(proxy, token="shared", cluster_id=3)
        monitor = asyncio.create_task(hub.run())
        try:
            await link.configure(
                dict(node_id="node", url=f"ws://127.0.0.1:{port}/ws/tunnel", version=DATA_TUNNEL_VERSION)
            )
            await until(lambda: hub.available(target))
            data_tunnel.tunnel_state.assert_awaited_with("node", 3)
            async with hub.client(target, 4) as client:
                yield client, hub, target, proxy, cancelled, seen, health, link
        finally:
            await link.stop()
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            await proxy.aclose()


async def test_disconnect_does_not_trip_engine_cooldown_on_reconnect(connected):
    client, hub, target, *_ = connected
    selector = EndpointSelector(reachable=hub.available, cooldown_seconds=60, failure_threshold=10)
    route = RouteTarget(1, "dep", target.base, "/chat/completions", "s", "vllm", 1, 1, engine=target)
    old = hub.session(target)
    calls = [asyncio.create_task(client.post(target.base + "/chat/completions", content=b"long")) for _ in range(10)]
    try:
        await until(lambda: sum(s._waiter is not None for s in old.streams.values()) == 10)
    finally:
        old.close()
        errors = await asyncio.gather(*calls, return_exceptions=True)

    for exc in errors:
        assert isinstance(exc, TunnelDisconnected)
        assert not isinstance(exc, Unavailable)
        selector.report_failure(route.endpoint_id, cooldown=_failure_counts_toward_cooldown(exc, 1))
    await until(lambda: hub.available(target))
    assert hub.session(target) is not old
    assert selector.select((route,)) is not None
    assert _failure_counts_toward_cooldown(httpx.RemoteProtocolError("engine reset"), 1)


async def test_closed_tunnel_response_releases_large_bodies_without_cyclic_gc(connected):
    client, _, target, *_ = connected
    data = b"x" * 524288
    response = await client.post(target.base + "/chat/completions", content=data)
    assert response.content == data
    assert await response.aread() == data
    assert response.elapsed.total_seconds() >= 0
    ref = weakref.ref(response)
    del response
    assert ref() is None


async def test_chat_tunnel_preserves_request_and_releases_cancelled_response(connected):
    regular, hub, target, _, cancelled, seen, *_ = connected
    timeout = httpx.Timeout(15, connect=3, pool=2)
    client = hub.chat_client(target, timeout)
    url = target.base + "/chat/completions"
    headers = {"content-type": "application/json", "authorization": "Bearer private"}
    expected = regular.build_request("POST", url, content=b"json", headers=headers, timeout=timeout)
    async with client.open_json(url, b"json", headers, stream=False) as response:
        request = response.request
        assert request.method == "POST" and request.url == expected.url
        assert request.headers == expected.headers
        assert request.extensions["timeout"] == timeout.as_dict()
        assert request.content == b"json" and isinstance(request.stream, httpx.AsyncByteStream)
        assert await response.aread() == b'{"ok":true}'
    assert response.is_closed and not hub.active

    started = asyncio.Event()

    async def read():
        async with client.open_json(url, b"long", headers, stream=True) as response:
            chunks = response.aiter_bytes()
            assert await anext(chunks) == b"data: hello\n\n"
            started.set()
            await anext(chunks)

    task = asyncio.create_task(read())
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(cancelled.wait(), 2)
    assert not hub.active and seen == [4, 4]


@pytest.mark.parametrize("status,stream", [(422, True), (422, False), (307, True)])
async def test_chat_tunnel_errors_close_without_replay(status, stream, monkeypatch):
    class Body(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            assert status != 307, "never wait for a streaming redirect body"
            yield b'{"error":{"message":"invalid model"}}'

        async def aclose(self):
            self.closed = True

    body = Body()
    target = EngineTarget("node", "instance", "tunnel", "http://engine/v1", "/health")
    client = DataTunnels(Settings()).chat_client(target, 5)
    send = AsyncMock(return_value=httpx.Response(status, headers={"location": "/other"}, stream=body))
    monkeypatch.setattr(client, "handle_async_request", send)
    with pytest.raises(httpx.HTTPStatusError) as failed:
        async with client.open_json(target.base + "/chat/completions", b"{}", {}, stream=stream):
            pytest.fail("failed status yielded a response")
    send.assert_awaited_once()
    assert failed.value.request is send.await_args.args[0]
    assert body.closed
    if status == 422:
        assert failed.value.response.json()["error"]["message"] == "invalid model"


async def test_chat_tunnel_timeout_retains_request_without_retry(monkeypatch):
    target = EngineTarget("node", "instance", "tunnel", "http://engine/v1", "/health")
    client = DataTunnels(Settings()).chat_client(target, 5)
    send = AsyncMock(side_effect=httpx.ReadTimeout("no headers"))
    monkeypatch.setattr(client, "handle_async_request", send)
    with pytest.raises(httpx.ReadTimeout) as failed:
        async with client.open_json(target.base + "/chat/completions", b"{}", {}, stream=True):
            pytest.fail("failed request yielded a response")
    send.assert_awaited_once()
    assert failed.value.request is send.await_args.args[0]


async def test_concurrent_requests_and_management(connected):
    client, hub, target, proxy, _, seen, _, _ = connected
    url = target.base + "/chat/completions"
    bodies = [bytes([n]) * (800000 + n) for n in range(4)]
    results = await asyncio.gather(
        *(client.post(url, content=body, headers={"authorization": "Bearer private"}) for body in bodies)
    )
    assert [r.content for r in results] == bodies
    assert sorted(seen) == [len(b) for b in bodies]
    assert len(hub.sessions) == 1
    result = await ControlAdapter(proxy).request(EngineRequest(instance_id="instance", operation="metrics"))
    assert result.body == "count 42"
    with pytest.raises(LookupError):
        await proxy.resolve("not-local")
    with pytest.raises(httpx.RemoteProtocolError):
        await client.post(target.base + "/../sleep")
    assert not hub.session(target).streams


async def test_small_json_response_shares_header_write(connected, monkeypatch):
    client, hub, target, *_ = connected
    session = hub.session(target)
    sid = session.conn.get_next_available_stream_id()
    batches = []
    receive = session.conn.receive_data

    def capture(data):
        events = receive(data)
        current = [type(event) for event in events if getattr(event, "stream_id", None) == sid]
        if current:
            batches.append(current)
        return events

    monkeypatch.setattr(session.conn, "receive_data", capture)
    response = await client.post(target.base + "/chat/completions", content=b"json")
    assert response.json() == {"ok": True}
    assert batches == [[ResponseReceived, DataReceived, StreamEnded]]
    assert not hub.active


async def test_buffered_node_post_forwards_compressed_bytes_without_decoding(connected):
    client, hub, target, proxy, _, seen, *_ = connected
    url = target.base + "/chat/completions"
    async with client.stream("POST", url, content=b"compressed") as response:
        assert response.headers["content-encoding"] == "gzip"
        raw = b"".join([chunk async for chunk in response.aiter_raw()])
        assert len(raw) == int(response.headers["content-length"])
        assert gzip.decompress(raw) == b'{"ok":true}'
    assert seen == [10] and not hub.active
    await until(lambda: not any(proxy._client._busy))


async def test_sse_headers_and_each_event_arrive_before_engine_produces_next_event(connected):
    client, _, target, _, resume, *_ = connected
    async with asyncio.timeout(2), client.stream("POST", target.base + "/chat/completions", content=b"slow-start") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        lines = r.aiter_lines()
        # Only release the next event once the current one has crossed the tunnel.
        for frame in ("first", "second", "third", "[DONE]"):
            resume.set()
            assert await anext(lines) == f"data: {frame}"
            assert await anext(lines) == ""
        assert [line async for line in lines] == []


async def test_node_does_not_send_buffered_first_chunk_beyond_response_credit(connected):
    client, hub, target, _, _, _, _, link = connected
    session = hub.session(target)
    session.conn.update_settings({SettingCodes.INITIAL_WINDOW_SIZE: 2})
    await session.flush()
    await until(lambda: link.session.conn.remote_settings.initial_window_size == 2)
    sid = session.conn.get_next_available_stream_id()
    async with client.stream("POST", target.base + "/chat/completions", content=b"abcdef") as response:
        chunks = response.aiter_raw()
        assert await anext(chunks) == b"ab"
        await until(lambda: sid in link.session.blocked)
        session.conn.increment_flow_control_window(4, sid)
        await session.flush()
        assert b"".join([data async for data in chunks]) == b"cdef"
    assert not hub.active


async def test_single_frame_upload_shares_header_write_and_streaming_upload_can_yield(connected, monkeypatch):
    client, hub, target, _, _, _, _, link = connected
    url = target.base + "/chat/completions"
    batches = []
    receive = link.session.conn.receive_data

    def record(data):
        events = receive(data)
        batches.append([type(e) for e in events if getattr(e, "stream_id", None) == sid])
        return events

    monkeypatch.setattr(link.session.conn, "receive_data", record)
    sid = hub.session(target).conn.get_next_available_stream_id()
    assert (await client.post(url, content=b"small")).content == b"small"
    assert [events for events in batches if events] == [[RequestReceived, DataReceived, StreamEnded]]

    # A paused upload must not hold up the entire session.
    started = asyncio.Event()
    resume = asyncio.Event()

    async def upload():
        yield b"first"
        started.set()
        await resume.wait()
        yield b"last"

    task = asyncio.create_task(client.post(url, content=upload()))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert (await client.post(url, content=b"")).content == b""
    finally:
        resume.set()
    assert (await task).content == b"firstlast"
    assert not hub.active


async def test_reset_while_out_of_credit_cleans_up_only_that_waiter(connected):
    client, hub, target, _, _, _, _, link = connected
    url = target.base + "/chat/completions"
    async with client.stream("POST", url, content=b"x" * (2 * WINDOW)) as response:
        assert response.status_code == 200
        await until(lambda: link.session.blocked)
        assert (await client.post(url, content=b"other")).content == b"other"
    await until(lambda: not link.session.blocked)
    assert not hub.active
    assert (await client.post(url, content=b"after")).content == b"after"


async def test_small_upload_waits_for_stream_credit(connected):
    client, hub, target, _, _, _, _, link = connected
    session = hub.session(target)
    peer = link.session
    peer.conn.update_settings({SettingCodes.INITIAL_WINDOW_SIZE: 0})
    await peer.flush()
    await until(lambda: session.conn.remote_settings.initial_window_size == 0)
    sid = session.conn.get_next_available_stream_id()
    upload = asyncio.create_task(client.post(target.base + "/chat/completions", content=b"small"))
    try:
        await until(lambda: sid in session.blocked and sid in peer.streams)
        assert not upload.done()
    finally:
        peer.conn.update_settings({SettingCodes.INITIAL_WINDOW_SIZE: WINDOW})
        await peer.flush()
    assert (await upload).content == b"small"
    assert not session.blocked and not hub.active


def test_tunnel_limits_match_wire_capability():
    assert Settings.model_fields["tunnel_node_max_streams"].default == 1024
    assert Settings.model_fields["tunnel_max_streams"].default == 2048
    assert Settings.model_fields["tunnel_response_window_mib"].default == 1
    cfg = Settings(tunnel_node_max_streams=2048, tunnel_max_streams=4096)
    assert cfg.tunnel_node_max_streams + PROBE_SLOTS == MAX_STREAMS
    with pytest.raises(ValidationError):
        Settings(tunnel_node_max_streams=2049)
    for size in (0, 2048):
        with pytest.raises(ValidationError):
            Settings(tunnel_response_window_mib=size)


@pytest.mark.parametrize("connected", [1, 16], indirect=True)
async def test_connection_window_only_limits_responses(connected):
    _, hub, target, *_, link = connected
    proxy = hub.session(target)
    expected = hub.cfg.tunnel_response_window_mib * 1024 * 1024
    await until(lambda: link.session.conn.outbound_flow_control_window == expected)
    assert proxy.conn.outbound_flow_control_window == 16 * 1024 * 1024
    assert proxy.conn.remote_settings.initial_window_size == WINDOW
    assert link.session.conn.remote_settings.initial_window_size == WINDOW


async def test_cancel_single_sse_and_probe_independently(connected):
    client, hub, target, _, cancelled, _, health, _ = connected
    url = target.base + "/chat/completions"
    async with client.stream("POST", url, content=b"long") as response:
        assert await anext(response.aiter_bytes()) == b"data: hello\n\n"
        assert (await client.post(url, content=b"short")).content == b"short"
    await asyncio.wait_for(cancelled.wait(), 2)
    health[0] = 503
    await until(lambda: not hub.available(target))
    assert hub.session(target) is not None
    with pytest.raises(Unavailable):
        await client.post(url, content=b"offline")
    health[0] = 200
    await until(lambda: hub.available(target))
    old = hub.session(target)
    old.close()
    assert not hub.available(target)
    await until(lambda: hub.available(target))
    assert hub.session(target) is not old


async def test_overload_and_slow_reader_do_not_block_other_streams(connected):
    client, hub, target, _, _, _, _, _ = connected
    url = target.base + "/chat/completions"
    session = hub.session(target)
    async with client.stream("POST", url, content=b"z" * 1024 * 1024) as slow:
        assert slow.status_code == 200
        session.limit = 1
        with pytest.raises(TunnelBusy):
            await client.post(url, content=b"over limit")
        session.limit = 64
        assert (await client.post(url, content=b"fast")).content == b"fast"
        assert len(await slow.aread()) == 1024 * 1024
    assert not hub.active


@pytest.mark.parametrize("peer_limit,configured,capacity", [(64, 256, 62), (1026, 96, 96)])
async def test_node_capacity_honors_peer_and_reserves_probes(connected, peer_limit, configured, capacity):
    client, hub, target, _, _, _, _, link = connected
    session = hub.session(target)
    assert session.conn.remote_settings.max_concurrent_streams == MAX_STREAMS
    session.node_limit = configured
    link.session.conn.update_settings({SettingCodes.MAX_CONCURRENT_STREAMS: peer_limit})
    await until(lambda: session.conn.remote_settings.max_concurrent_streams == peer_limit)
    url = target.base + "/chat/completions"
    responses = []

    async def hold():
        request = client.build_request("POST", url, content=b"long")
        responses.append(await client.send(request, stream=True))

    try:
        await asyncio.gather(*(hold() for _ in range(capacity)))
        assert all(r.status_code == 200 for r in responses)
        with pytest.raises(TunnelBusy):
            await client.post(url, content=b"full")
        async with hub.client(target, 4, probe=True) as probe:
            assert (await probe.get("http://engine/health")).status_code == 200
    finally:
        await asyncio.gather(*(r.aclose() for r in responses))
    await until(lambda: not hub.active)
    assert (await client.post(url, content=b"recovered")).content == b"recovered"


async def test_large_transfer_respects_peer_frame_limit_and_returns_credit(connected):
    client, hub, target, _, _, _, _, link = connected
    session = hub.session(target)
    url = target.base + "/chat/completions"
    await until(lambda: session.conn.max_outbound_frame_size == FRAME_SIZE)
    # A rolling upgrade can leave the other end with the original 16 KiB limit.
    link.session.conn.update_settings({SettingCodes.MAX_FRAME_SIZE: 16384})
    await link.session.flush()
    await until(lambda: session.conn.max_outbound_frame_size == 16384)
    body = bytes(range(256)) * (WINDOW // 256 + 1)
    # Cross the connection window with many short-lived streams and odd tails.
    for _ in range(9):
        replies = await asyncio.gather(*(client.post(url, content=body) for _ in range(8)))
        assert all(reply.content == body for reply in replies)
    assert not hub.active


async def test_two_instances_share_only_transport(connected):
    _, hub, target, _, _, _, _, _ = connected
    other = EngineTarget(target.node_id, "unregistered", "tunnel", target.base, "/health")
    hub.targets.add(other)
    hub.wake.set()
    await until(lambda: other in hub.probes and hub.probes[other].failures)
    assert not hub.available(other)
    assert hub.available(target)
    assert hub.session(other) is hub.session(target)


def test_data_tunnel_url():
    from llmpod.core.exceptions import ConfigError
    from llmpod.services.node_tunnel import tunnel_url

    settings = Settings(proxy_advertise_url="https://api.example.org", proxy_tunnel_url="")
    assert tunnel_url(settings) == "wss://api.example.org/ws/tunnel"
    settings.proxy_tunnel_url = "https://api.example.org"
    with pytest.raises(ConfigError):
        tunnel_url(settings)


async def test_tunnel_state_follows_maintenance_and_cluster_without_control(monkeypatch):
    from llmpod.services import node_tunnel

    node = SimpleNamespace(cluster_id=3, network_mode="tunnel", status="offline")

    @asynccontextmanager
    async def db_context():
        yield SimpleNamespace(get=AsyncMock(return_value=node))

    monkeypatch.setattr(node_tunnel, "get_db_context", db_context)
    monkeypatch.setattr(node_tunnel, "validate_cluster", AsyncMock(return_value=True))
    assert await node_tunnel.tunnel_state("node", 3) is node_tunnel.TunnelState.ACTIVE
    for status in (node_tunnel.NodeStatus.MAINTENANCE, node_tunnel.NodeStatus.DRAINED):
        node.status = status
        assert await node_tunnel.tunnel_state("node", 3) is node_tunnel.TunnelState.DRAIN
    node_tunnel.validate_cluster.return_value = False
    assert await node_tunnel.tunnel_state("node", 3) is node_tunnel.TunnelState.CLOSED
    node_tunnel.validate_cluster.return_value = True
    assert await node_tunnel.tunnel_state("node", 4) is node_tunnel.TunnelState.CLOSED
    node.network_mode = "direct"
    assert await node_tunnel.tunnel_state("node", 3) is node_tunnel.TunnelState.CLOSED
    node = None
    assert await node_tunnel.tunnel_state("node", 3) is node_tunnel.TunnelState.CLOSED


async def test_data_handshake_uses_node_token_file_and_registered_identity(tmp_path, monkeypatch):
    token_file = tmp_path / "node_token"
    hub = DataTunnels(Settings(node_token="", node_token_file=str(token_file)))
    state = AsyncMock(return_value=data_tunnel.TunnelState.ACTIVE)
    monkeypatch.setattr(data_tunnel, "tunnel_state", state)
    headers = {"authorization": "Bearer shared", "x-llmpod-node-id": "node", "x-llmpod-cluster-id": "3"}

    async def rejected(values):
        ws = SimpleNamespace(headers=values, close=AsyncMock(), accept=AsyncMock())
        await hub.serve(ws)
        ws.close.assert_awaited_once_with(code=1008)
        ws.accept.assert_not_awaited()

    await rejected(headers)
    token_file.write_text("shared\n")
    for field in headers:
        await rejected({k: v for k, v in headers.items() if k != field})
    await rejected(headers | {"authorization": "Bearer wrong"})
    state.assert_not_awaited()
    state.return_value = data_tunnel.TunnelState.DRAIN
    await rejected(headers)
    state.assert_awaited_once_with("node", 3)


async def test_control_reconnect_keeps_the_same_data_stream(connected):
    client, hub, target, _, resume, seen, _, link = connected
    session = hub.session(target)
    async with client.stream("POST", target.base + "/chat/completions", content=b"slow-start") as response:
        chunks = response.aiter_bytes()
        resume.set()
        assert await anext(chunks) == b"data: first\n\n"
        await link.configure(dict(link.params))
        assert hub.session(target) is session
        for frame in (b"second", b"third", b"[DONE]"):
            resume.set()
            assert await anext(chunks) == b"data: " + frame + b"\n\n"
    assert seen == [len(b"slow-start")]


async def test_snapshot_and_recovery_resolve_by_replica():
    from llmpod.apps.proxyserver.snapshot import engine_targets

    db = SimpleNamespace(
        execute=AsyncMock(
            return_value=[
                ("replica-a", "dep", "instance-a", "node-a", "direct"),
                ("replica-b", "dep", "instance-b", "node-b", "tunnel"),
            ]
        )
    )
    endpoints = [
        SimpleNamespace(
            id=i,
            deployment_id="dep",
            model_deployment_replica_id="replica-" + letter,
            api_base="http://192.0.2.1/v1",
            engine_type="vllm",
        )
        for i, letter in enumerate("abc")
    ]
    result = await engine_targets(db, endpoints)
    assert set(result) == {0, 1}
    assert result[0].instance_id == "instance-a" and result[0].mode == "direct"
    assert result[1].node_id == "node-b" and result[1].mode == "tunnel"
    db.execute.assert_awaited_once()


@pytest.fixture
def fast_rechecks(monkeypatch):
    monkeypatch.setattr(data_tunnel, "_RECHECK_SECONDS", 0.02)


@pytest.mark.parametrize("error", [TimeoutError, ConnectionError])
async def test_status_write_failure_keeps_streams_and_maintenance_checks(fast_rechecks, connected, monkeypatch, error):
    client, hub, target, _, resume, *_ = connected
    session = hub.session(target)
    write = AsyncMock(side_effect=error)
    async with client.stream("POST", target.base + "/chat/completions", content=b"slow-start") as response:
        chunks = response.aiter_bytes()
        resume.set()
        assert await anext(chunks) == b"data: first\n\n"
        monkeypatch.setattr(data_tunnel, "get_redis", lambda: SimpleNamespace(set=write))
        await until(lambda: write.await_count >= 2)
        assert hub.session(target) is session
        resume.set()
        assert await anext(chunks) == b"data: second\n\n"
        data_tunnel.tunnel_state.return_value = data_tunnel.TunnelState.CLOSED
        with pytest.raises(TunnelDisconnected):
            await anext(chunks)


async def test_maintenance_keeps_existing_sse_until_done_and_refuses_new_streams(fast_rechecks, connected):
    client, hub, target, _, resume, seen, *_ = connected
    session = hub.session(target)
    url = target.base + "/chat/completions"
    async with asyncio.timeout(4), client.stream("POST", url, content=b"slow-start") as response:
        lines = response.aiter_lines()
        resume.set()
        assert await anext(lines) == "data: first"
        assert await anext(lines) == ""

        data_tunnel.tunnel_state.return_value = data_tunnel.TunnelState.DRAIN
        await until(lambda: session.draining)
        assert not hub.available(target)
        with pytest.raises(Unavailable):
            await client.post(url, content=b"new")
        assert not session.closed and hub.sessions[target.node_id] is session
        for frame in ("second", "third", "[DONE]"):
            resume.set()
            assert await anext(lines) == f"data: {frame}"
            assert await anext(lines) == ""
        assert [line async for line in lines] == []

    await until(lambda: session.closed and target.node_id not in hub.sessions)
    assert seen == [len(b"slow-start")] and not hub.active


async def test_node_removal_interrupts_maintenance_grace_period(fast_rechecks, connected):
    client, hub, target, *_ = connected
    session = hub.session(target)
    async with (
        asyncio.timeout(4),
        client.stream("POST", target.base + "/chat/completions", content=b"long") as response,
    ):
        chunks = response.aiter_bytes()
        assert await anext(chunks) == b"data: hello\n\n"
        data_tunnel.tunnel_state.return_value = data_tunnel.TunnelState.DRAIN
        await until(lambda: session.draining)
        data_tunnel.tunnel_state.return_value = data_tunnel.TunnelState.CLOSED
        with pytest.raises(httpx.RemoteProtocolError):
            await anext(chunks)
        await until(lambda: session.closed and target.node_id not in hub.sessions)


async def test_upgrade_drains_then_resumes_after_rollback(connected):
    client, hub, target, _, _, _, _, link = connected
    url = target.base + "/chat/completions"
    async with client.stream("POST", url, content=b"long") as response:
        assert await anext(response.aiter_bytes()) == b"data: hello\n\n"
        draining = asyncio.create_task(link.suspend())
        await until(lambda: not hub.available(target))
        assert not draining.done()
    await asyncio.wait_for(draining, 3)
    assert not hub.available(target)
    await link.resume()
    await until(lambda: hub.available(target))
    assert (await client.post(url, content=b"back")).content == b"back"


async def test_direct_probe_threshold_recovery_without_control_session():
    hub = DataTunnels(Settings(engine_probe_failures=2))
    target = EngineTarget("direct", "instance", "direct", "http://engine.test:9000/v1", "/health")
    state = hub.probes[target] = data_tunnel.Probe(None, True)
    replies = iter([503, 503, 200])

    def handler(request):
        assert str(request.url) == "http://engine.test:9000/health"
        return httpx.Response(next(replies))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for available in [True, False, True]:
            await hub._probe(target, state, client)
            assert hub.available(target) is available
    assert not hub.sessions
