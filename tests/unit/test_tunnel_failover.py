"""隧道失败时，转发循环按提交状态决定能否换端，按失败来源决定是否冷却。"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from llmpod.apps.proxyserver.app import ProxyRuntime
from llmpod.apps.proxyserver.authn import ApiKeyContext
from llmpod.apps.proxyserver.bodystore import LocalFileBodyStore
from llmpod.apps.proxyserver.data_tunnel import Probe
from llmpod.apps.proxyserver.inference_handler import _forward_with_failover, _note_endpoint_success, _note_failure
from llmpod.apps.proxyserver.protocol import ADAPTERS
from llmpod.apps.proxyserver.request_logger import RequestLogger
from llmpod.apps.proxyserver.routing.health import Caller
from llmpod.apps.proxyserver.routing.selector import EndpointSelector
from llmpod.apps.proxyserver.snapshot import EngineTarget, RouteEntry, RouteTarget
from llmpod.config.operations import OPENAI_CHAT
from llmpod.tunnel.h2_session import Session, TunnelBusy, TunnelDisconnected, Unavailable


def _route(with_backup):
    tunnel = EngineTarget("node", "head", "tunnel", "http://engine-fail.test/v1", "/health")
    direct = EngineTarget("dnode", "dhead", "direct", "http://engine.test/v1", "/health")
    primary = RouteTarget(11, "dep-2", tunnel.base, "/chat/completions", "s", "vllm", 1, 5, engine=tunnel)
    backup = RouteTarget(10, "dep-1", direct.base, "/chat/completions", "s", "vllm", 1, 0, engine=direct)
    return RouteEntry(
        1,
        "m1",
        "published",
        None,
        None,
        failover_enabled=True,
        failover_max_retries=1,
        targets=(primary, backup) if with_backup else (primary,),
    )


@pytest.mark.parametrize(
    "error,with_backup,retries,logged_status,cooldown",
    [
        (Unavailable("not submitted"), True, 1, 200, False),
        (TunnelBusy("full"), True, 1, 200, False),
        (TunnelBusy("full"), False, 0, 503, False),
        (TunnelDisconnected("lost"), True, 0, 502, False),
        (httpx.RemoteProtocolError("unknown submission"), True, 0, 502, True),
    ],
)
async def test_tunnel_failover_and_accounting(tmp_path, error, with_backup, retries, logged_status, cooldown):
    entry = _route(with_backup)
    primary = entry.targets[0]
    runtime = ProxyRuntime()
    # 一次失败即冷却，随后直接用选择器检查该端点是否仍可选。
    runtime.selector = EndpointSelector(reachable=runtime.tunnels.available, failure_threshold=1, cooldown_seconds=60)
    session = SimpleNamespace(draining=False, ready=asyncio.Event(), request=AsyncMock(side_effect=error))
    session.ready.set()
    runtime.tunnels.sessions[primary.engine.node_id] = session
    runtime.tunnels.probes[primary.engine] = Probe(session, True)
    runtime.logger = RequestLogger(
        db_factory=None, store=LocalFileBodyStore(root=tmp_path), snapshot_enabled=lambda: False
    )
    runtime.log_db = SimpleNamespace(add=Mock(), flush=AsyncMock(), commit=AsyncMock())

    direct = Mock(return_value=httpx.Response(200, json={"model": "s", "choices": []}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(direct)) as client:
        await _forward_with_failover(
            runtime=runtime,
            redis=None,
            ctx=ApiKeyContext(1, None, frozenset({"m1"}), None, None, None, {}),
            entry=entry,
            held=None,
            reserved=None,
            adapter=ADAPTERS[OPENAI_CHAT],
            body={"model": "m1", "messages": [{"role": "user", "content": "hi"}]},
            operation=OPENAI_CHAT,
            request_id="req",
            start=time.monotonic(),
            get_client=lambda *_: client,
            passthrough_headers=None,
        )

    session.request.assert_awaited_once()
    assert direct.call_count == retries
    if retries:
        assert direct.call_args.args[0].url.host == "engine.test"
    assert runtime.tunnels.available(primary.engine)
    caller = Caller(1, None, entry.route_id, OPENAI_CHAT)
    assert (runtime.selector.select((primary,), caller=caller) is None) is cooldown
    assert runtime.selector.select((primary,)) is not None

    await asyncio.gather(*runtime.log_tasks)
    runtime.log_db.add.assert_called_once()
    row = runtime.log_db.add.call_args.args[0]
    assert row.http_status == logged_status
    assert row.retry_count == retries
    assert row.endpoint_id == (10 if retries else 11)


@pytest.mark.parametrize(
    "cause, expected",
    [
        ("draining", TunnelBusy),
        ("pool", TunnelBusy),
        ("connect", httpx.ConnectError),
        ("timeout", httpx.ReadTimeout),
        ("unknown", httpx.RemoteProtocolError),
        ("after-headers", httpx.RemoteProtocolError),
    ],
)
async def test_node_failure_crosses_wire_without_replaying_uncertain_requests(cause, expected):
    """网关已经发出请求，节点先进入排空或转发时出错。使用真实 h2 编解码。"""
    to_node, to_proxy = asyncio.Queue(), asyncio.Queue()

    async def engine(stream):
        if cause == "after-headers":
            await stream.start_response([(b":status", b"200")])
            stream.session.conn.reset_stream(stream.sid, error_code=7)
            await stream.session.flush()
            return
        raise {"pool": httpx.PoolTimeout, "connect": httpx.ConnectError, "timeout": httpx.ReadTimeout}.get(
            cause, RuntimeError
        )("engine failed")

    handler = AsyncMock(side_effect=engine)
    proxy = Session(to_proxy.get, to_node.put)
    node = Session(to_node.get, to_proxy.put, handler)
    tasks = [asyncio.create_task(session.run()) for session in (proxy, node)]
    try:
        async with asyncio.timeout(3):
            await asyncio.gather(proxy.ready.wait(), node.ready.wait())
            node.draining = cause == "draining"
            with pytest.raises(expected) as failed:
                response = await proxy.request(httpx.Request("POST", "http://engine/chat", content=b"{}"), "head")
                try:
                    await response.aread()
                finally:
                    await response.aclose()
            assert type(failed.value) is expected
            assert handler.await_count == int(not node.draining)
            assert not proxy.active
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def test_runtime_selector_uses_injected_proxy_settings():
    from llmpod.config.settings import Settings

    cfg = Settings(_env_file=None, upstream_failure_threshold=1, upstream_cooldown_seconds=20, affinity_enabled=True)
    runtime = ProxyRuntime(cfg)
    assert runtime.selector.affinity_enabled
    target = _route(True).targets[1]
    assert runtime.selector.select((target,))
    runtime.selector.report_failure(target.endpoint_id, cooldown=True)
    assert runtime.selector.select((target,)) is None


@pytest.mark.parametrize("cancel", [False, True])
async def test_temporary_client_closes_independently_of_responses_stream(monkeypatch, cancel):
    from llmpod.config.operations import OPENAI_RESPONSES

    runtime = ProxyRuntime()
    runtime.logger = None
    entry = _route(False)
    primary = entry.targets[0]
    released = asyncio.Event()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'event: response.created\ndata: {"type":"response.created","response":{"model":"s"}}\n\n'
            yield b'event: response.completed\ndata: {"type":"response.completed","response":{"status":"completed"}}\n\n'

        async def aclose(self):
            released.set()

    session = SimpleNamespace(draining=False, ready=asyncio.Event())
    session.ready.set()
    session.request = AsyncMock(
        return_value=httpx.Response(200, stream=Body(), headers={"content-type": "text/event-stream"})
    )
    runtime.tunnels.sessions[primary.engine.node_id] = session
    runtime.tunnels.probes[primary.engine] = Probe(session, True)
    temp = runtime.tunnels.client(primary.engine, 10)
    monkeypatch.setattr(runtime.tunnels, "client", lambda *_: temp)
    async with httpx.AsyncClient() as direct:
        response = await _forward_with_failover(
            runtime=runtime,
            redis=None,
            ctx=ApiKeyContext(1, None, frozenset({"m1"}), None, None, None, {}),
            entry=entry,
            held=None,
            reserved=None,
            adapter=ADAPTERS[OPENAI_RESPONSES],
            body={"model": "m1", "input": "hi", "stream": True},
            operation=OPENAI_RESPONSES,
            request_id="req",
            start=time.monotonic(),
            get_client=lambda *_: direct,
            passthrough_headers=None,
        )
        assert temp.is_closed and not direct.is_closed
        assert not released.is_set()
        assert runtime.selector.health.active
        assert b"response.created" in await anext(response.body_iterator)
        if cancel:
            await response.body_iterator.aclose()
        else:
            assert b"response.completed" in b"".join([part async for part in response.body_iterator])
        assert released.is_set()
        assert not runtime.selector.health.active


@pytest.mark.parametrize("outcome", ["success", "connect_error"])
def test_delayed_inference_result_does_not_change_replacement_session(outcome):
    runtime = ProxyRuntime()
    runtime.selector.health.threshold = 1
    target = _route(False).targets[0]
    caller = Caller(1, None, 1, OPENAI_CHAT)

    def reconnect():
        session = SimpleNamespace(draining=False, ready=asyncio.Event())
        session.ready.set()
        runtime.tunnels.sessions[target.engine.node_id] = session
        probe = Probe(session, False, failure_scope="unsupported")
        runtime.tunnels.probes[target.engine] = probe
        return probe

    previous = reconnect()
    attempt = runtime.selector.health.begin(target, caller, probe=previous)
    assert not runtime.selector.select((target,), caller=caller)
    replacement = reconnect()
    assert runtime.selector.select((target,), caller=caller)
    if outcome == "success":
        _note_endpoint_success(runtime, attempt, None, "")
    else:
        _note_failure(runtime, attempt, httpx.ConnectError("stale"))
    attempt.release()
    assert runtime.selector.select((target,), caller=caller)
    assert replacement.needs_validation and not replacement.healthy
    assert not runtime.selector.health.active and not runtime.selector.health.validating
