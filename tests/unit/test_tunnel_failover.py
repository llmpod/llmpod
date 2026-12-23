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
from llmpod.apps.proxyserver.inference_handler import _forward_with_failover
from llmpod.apps.proxyserver.protocol import ADAPTERS
from llmpod.apps.proxyserver.request_logger import RequestLogger
from llmpod.apps.proxyserver.routing.selector import EndpointSelector
from llmpod.apps.proxyserver.snapshot import EngineTarget, RouteEntry, RouteTarget
from llmpod.config.operations import OPENAI_CHAT
from llmpod.tunnel.h2_session import TunnelBusy, TunnelDisconnected, Unavailable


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
    assert (runtime.selector.select((primary,)) is None) is cooldown

    await asyncio.gather(*runtime.log_tasks)
    runtime.log_db.add.assert_called_once()
    row = runtime.log_db.add.call_args.args[0]
    assert row.http_status == logged_status
    assert row.retry_count == retries
    assert row.endpoint_id == (10 if retries else 11)
