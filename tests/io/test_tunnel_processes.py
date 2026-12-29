"""Three processes with real control and data sockets and failed Redis status writes."""

import asyncio
import multiprocessing
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from llmpod.apps.manager import app as manager, bootstrap
from llmpod.apps.manager.nodehub import NodeHub
from llmpod.apps.node.engine_proxy import DataLink, EngineProxyService, LocalEngine
from llmpod.apps.proxyserver import data_tunnel
from llmpod.config.settings import Settings
from llmpod.apps.proxyserver.tunnel_state import TunnelState
from llmpod.tunnel.client import TunnelClient
from llmpod.tunnel.schemas.system import DATA_TUNNEL_VERSION
from tests.io.test_data_tunnel_loopback import serve, until


async def _proxy(node_id, events, stop):
    hub = data_tunnel.DataTunnels(Settings(_env_file=None, node_token="shared"))
    redis = SimpleNamespace(set=AsyncMock(side_effect=ConnectionError))
    data_tunnel.get_redis = lambda: redis
    data_tunnel.tunnel_state = AsyncMock(return_value=TunnelState.ACTIVE)
    data_tunnel._RECHECK_SECONDS = 0.1
    app = FastAPI()
    app.add_api_websocket_route("/ws/tunnel", hub.serve)
    original = None

    @app.get("/probe")
    async def probe():
        nonlocal original
        if original is None:
            await until(lambda: node_id in hub.sessions and redis.set.await_count >= 2)
            original = hub.sessions[node_id]
        if hub.sessions.get(node_id) is not original:
            return False
        response = await original.request(httpx.Request("GET", "http://engine/health"), "instance", probe=True)
        try:
            return await response.aread() == b'{"ready":true}'
        finally:
            await response.aclose()

    async with serve(app) as proxy_port:
        events.put(proxy_port)
        await asyncio.to_thread(stop.wait)


async def _node(port, node_id, events, stop):
    proxy = EngineProxyService(None, lambda: node_id)
    proxy.resolve = AsyncMock(return_value=LocalEngine(port, "vllm"))
    link = DataLink(proxy, token="shared", cluster_id=1)

    async def configure(params):
        await link.configure(params)
        events.put(params)

    control = TunnelClient(
        f"ws://127.0.0.1:{port}/ws/node",
        node_id=node_id,
        token="shared",
        cluster_id=1,
        network_mode="tunnel",
        heartbeat_interval=1,
        reconnect_fast_interval=0,
        notification_handlers={"$data_tunnel": configure},
    )
    task = asyncio.create_task(control.run())
    try:
        await asyncio.to_thread(stop.wait)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await link.stop()
        await proxy.aclose()


def _run(worker, *args):
    asyncio.run(worker(*args))


@asynccontextmanager
async def _process(ctx, worker, *args):
    stop = ctx.Event()
    process = ctx.Process(target=_run, args=(worker, *args, stop))
    process.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.to_thread(process.join, 8)
        if process.is_alive():
            process.kill()
            await asyncio.to_thread(process.join)
        assert process.exitcode == 0


@pytest.mark.loopback
async def test_shared_token_data_session_survives_control_reconnect_and_failed_status_writes(monkeypatch):
    node_id = uuid4().hex
    ctx = multiprocessing.get_context("spawn")
    events = ctx.Queue()
    registration = asyncio.Lock()

    async def next_event():
        return await asyncio.to_thread(events.get, True, 12)

    @asynccontextmanager
    async def db():
        yield SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(cluster_id=1)))

    async def register(*args, **kwargs):
        async with registration:
            return node_id, False

    monkeypatch.setattr(bootstrap, "get_db_context", db)
    monkeypatch.setattr(bootstrap, "node_tombstone_hit", AsyncMock(return_value=False))
    monkeypatch.setattr(bootstrap, "register_node", register)
    monkeypatch.setattr(bootstrap, "validate_cluster", AsyncMock(return_value=True))
    monkeypatch.setattr(bootstrap, "touch_node_heartbeat", AsyncMock())
    monkeypatch.setattr(bootstrap, "sync_gpus", AsyncMock())
    monkeypatch.setattr(bootstrap, "mark_node_offline", AsyncMock())
    monkeypatch.setattr(bootstrap, "send_node_upgrade", AsyncMock(return_value=(False, "")))
    monkeypatch.setattr(manager, "node_hub", NodeHub())
    app = FastAPI()
    app.include_router(manager.create_manager_router())

    @app.get("/health")
    async def health():
        return {"ready": True}

    async with serve(app) as manager_port, _process(ctx, _proxy, node_id, events):
        proxy_port = await next_event()
        url = f"ws://127.0.0.1:{proxy_port}/ws/tunnel"
        cfg = Settings(_env_file=None, proxy_tunnel_url=url, node_heartbeat_interval=1)
        monkeypatch.setattr(manager, "manager_lifespan", SimpleNamespace(node_token="shared", settings=cfg))
        async with (
            httpx.AsyncClient(trust_env=False, timeout=8) as client,
            _process(ctx, _node, manager_port, node_id, events),
        ):

            async def probe():
                response = await client.get(f"http://127.0.0.1:{proxy_port}/probe")
                assert response.raise_for_status().json() is True

            configuration = await next_event()
            assert configuration == {"version": DATA_TUNNEL_VERSION, "url": url, "node_id": node_id}
            await probe()

            control = manager.node_hub.get(node_id).channel
            # Delay re-registration until the probe has finished, regardless of reconnect jitter.
            async with registration:
                await control.close()
                assert manager.node_hub.get(node_id) is None
                await probe()

            assert await next_event() == configuration
            assert manager.node_hub.get(node_id).channel is not control
            await probe()
