"""In-memory h2 sessions, probes and tunnel authorization."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpcore
import httpx
import pytest
from h2.exceptions import TooManyStreamsError
from h2.settings import SettingCodes
from pydantic import ValidationError

from llmpod.apps.proxyserver import data_tunnel
from llmpod.apps.proxyserver.data_tunnel import DataTunnels
from llmpod.apps.proxyserver.snapshot import EngineTarget
from llmpod.config.settings import Settings
from llmpod.core.engine_http import EngineHTTPClient
from llmpod.tunnel.h2_session import (
    MAX_STREAMS,
    PROBE_SLOTS,
    Session,
    Stream,
    TunnelBusy,
    TunnelDisconnected,
)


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
    client = DataTunnels(Settings(_env_file=None)).chat_client(target, 5)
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


@pytest.mark.parametrize("stream", [False, True])
async def test_chat_tunnel_limits_error_body_and_keeps_retry_hint(monkeypatch, stream):
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * (32 * 1024)
            pytest.fail("error body read past the diagnostic limit")

    target = EngineTarget("node", "instance", "tunnel", "http://engine/v1", "/health")
    client = DataTunnels(Settings(_env_file=None)).chat_client(target, 5)
    response = httpx.Response(429, headers={"retry-after": "7"}, stream=Body())
    monkeypatch.setattr(client, "handle_async_request", AsyncMock(return_value=response))
    with pytest.raises(httpx.HTTPStatusError) as failed:
        async with client.open_json(target.base + "/chat/completions", b"{}", {}, stream=stream):
            pytest.fail("failed status yielded a response")
    assert response.is_closed
    assert failed.value.response.status_code == 429
    assert failed.value.response.headers["retry-after"] == "7"
    assert len(failed.value.response.content) == 16 * 1024


async def test_chat_tunnel_timeout_retains_request_without_retry(monkeypatch):
    target = EngineTarget("node", "instance", "tunnel", "http://engine/v1", "/health")
    client = DataTunnels(Settings(_env_file=None)).chat_client(target, 5)
    send = AsyncMock(side_effect=httpx.ReadTimeout("no headers"))
    monkeypatch.setattr(client, "handle_async_request", send)
    with pytest.raises(httpx.ReadTimeout) as failed:
        async with client.open_json(target.base + "/chat/completions", b"{}", {}, stream=True):
            pytest.fail("failed request yielded a response")
    send.assert_awaited_once()
    assert failed.value.request is send.await_args.args[0]


def test_tunnel_limits_match_wire_capability():
    assert Settings.model_fields["tunnel_node_max_streams"].default == 1024
    assert Settings.model_fields["tunnel_max_streams"].default == 2048
    assert Settings.model_fields["tunnel_response_window_mib"].default == 1
    cfg = Settings(_env_file=None, tunnel_node_max_streams=2048, tunnel_max_streams=4096)
    assert cfg.tunnel_node_max_streams + PROBE_SLOTS == MAX_STREAMS
    with pytest.raises(ValidationError):
        Settings(_env_file=None, tunnel_node_max_streams=2049)
    for size in (0, 2048):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, tunnel_response_window_mib=size)


def test_data_tunnel_url():
    from llmpod.core.exceptions import ConfigError
    from llmpod.core.advertise import tunnel_url

    settings = Settings(_env_file=None, proxy_advertise_url="https://api.example.org", proxy_tunnel_url="")
    assert tunnel_url(settings) == "wss://api.example.org/ws/tunnel"
    settings.proxy_tunnel_url = "https://api.example.org"
    with pytest.raises(ConfigError):
        tunnel_url(settings)


async def test_tunnel_state_follows_maintenance_and_cluster_without_control(monkeypatch):
    from llmpod.apps.proxyserver import tunnel_state as node_tunnel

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
    hub = DataTunnels(Settings(_env_file=None, node_token="", node_token_file=str(token_file)))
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


async def test_snapshot_and_recovery_resolve_by_replica():
    from llmpod.apps.proxyserver.snapshot import engine_targets

    db = SimpleNamespace(
        execute=AsyncMock(
            return_value=[
                ("replica-a", "dep", "instance-a", "node-a", "direct"),
                ("replica-b", "dep", "instance-b", "node-b", "tunnel"),
                ("replica-c", "other", "instance-c", "node-c", "direct"),
                ("replica-d", "dep", "instance-d1", "node-d", "direct"),
                ("replica-d", "dep", "instance-d2", "node-d", "direct"),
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
        for i, letter in enumerate("abcde")
    ]
    result = await engine_targets(db, endpoints)
    assert set(result) == {0, 1}
    assert result[0].instance_id == "instance-a" and result[0].mode == "direct"
    assert result[1].node_id == "node-b" and result[1].mode == "tunnel"
    db.execute.assert_awaited_once()


async def test_direct_probe_threshold_recovery_without_control_session():
    hub = DataTunnels(Settings(_env_file=None, engine_probe_failures=2))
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
            assert state.failure_scope == (None if state.last_success else "engine")
    assert state.recovered_at == state.last_success and state.last_success is not None
    assert not hub.sessions


async def test_global_buffer_budget_covers_upload_and_releases_after_cancel():
    budget = DataTunnels(Settings(_env_file=None, tunnel_buffer_budget_mib=1)).buffer_budget
    first, second = [Session(AsyncMock(), AsyncMock(), buffer_budget=budget) for _ in range(2)]
    for session in (first, second):
        session.conn, _ = _h2_pair(18)
        session.ready.set()
    upload = httpx.Request("POST", "http://engine/v1/chat/completions", content=b"a" * (256 * 1024))
    request = asyncio.create_task(first.request(upload, "one"))
    try:
        await until(lambda: budget.used)
        with pytest.raises(TunnelBusy, match="缓冲区"):
            await second.request(httpx.Request("GET", "http://engine/health"), "two", probe=True)
        assert not second.streams and not second.conn.streams
    finally:
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
    assert budget.used == 0


async def test_status_timestamp_and_legacy_gateways(monkeypatch):
    from llmpod.apps.webserver.services import node_service as node_tunnel

    nodes = [SimpleNamespace(id=str(i), network_mode="tunnel") for i in range(3)]
    states = ["online|1234", "offline", None]
    monkeypatch.setattr(node_tunnel, "get_redis", lambda: SimpleNamespace(mget=AsyncMock(return_value=states)))
    await node_tunnel.enrich_tunnel_status(nodes)
    assert [(node.tunnel_status, node.tunnel_observed_at) for node in nodes] == [
        ("online", 1234),
        ("offline", None),
        ("unknown", None),
    ]


@pytest.mark.parametrize("status", [200, 503])
async def test_probe_discards_result_after_session_replacement(monkeypatch, status):
    target = EngineTarget("node", "head", "tunnel", "http://engine/v1", "/health")
    hub = DataTunnels(Settings(_env_file=None))
    session = SimpleNamespace(ready=asyncio.Event(), draining=False)
    session.ready.set()
    hub.sessions["node"] = session
    state = hub.probes[target] = data_tunnel.Probe(session, False)

    def replace(request):
        hub.sessions["node"] = SimpleNamespace(ready=session.ready, draining=False)
        return httpx.Response(status)

    client = httpx.AsyncClient(transport=httpx.MockTransport(replace))
    monkeypatch.setattr(hub, "client", lambda *args, **kwargs: client)
    assert await hub._probe(target, state, None) is None
    assert not state.healthy and state.reason is None and state.failures == 0
    assert client.is_closed


@pytest.mark.parametrize("operation", ["sleep", "wake_up"])
def test_engine_control_operations_are_read_only(operation):
    from llmpod.tunnel.schemas.engine import EngineRequest

    with pytest.raises(ValidationError):
        EngineRequest(operation=operation, instance_id="instance")
