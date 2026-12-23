"""节点在升级窗口内仍须正确处理运行中的推理流。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from llmpod.apps.node.agent import NodeAgent
from llmpod.apps.node.agent_store import TaskStore
from llmpod.apps.node.engine_proxy import DataLink, EngineProxyService
from llmpod.tunnel.schemas.system import DATA_TUNNEL_VERSION
from llmpod.utils.docker_naming import (
    LABEL_ENGINE_PORT,
    LABEL_ENGINE_TYPE,
    LABEL_INSTANCE_ID,
    LABEL_MANAGED,
    LABEL_NODE_ID,
)


def _container(name, labels):
    managed = {LABEL_MANAGED: "true", LABEL_NODE_ID: "node", LABEL_INSTANCE_ID: name}
    return SimpleNamespace(name=name, state="running", labels={**managed, **labels})


async def test_worker_does_not_require_task_store_for_labeled_instance(tmp_path):
    store = TaskStore(str(tmp_path / "tasks.sqlite"))
    await store.init()
    head = _container("head", {LABEL_ENGINE_PORT: "8000", LABEL_ENGINE_TYPE: "vllm"})
    worker = _container("worker", {})
    deployer = SimpleNamespace(list=AsyncMock(return_value=[head, worker]))
    proxy = EngineProxyService(deployer, lambda: "node", store)
    try:
        assert (await proxy.resolve("head")).port == 8000
    finally:
        await store.close()
    proxy.expire = 0
    assert (await proxy.resolve("head")).port == 8000


async def test_legacy_lookup_only_for_requested_instance_and_cached():
    store = SimpleNamespace(legacy_engine_port=AsyncMock(return_value=8123))
    old = _container("old", {})
    worker = _container("worker", {})
    deployer = SimpleNamespace(list=AsyncMock(return_value=[worker, old]))
    proxy = EngineProxyService(deployer, lambda: "node", store)
    assert (await proxy.resolve("old")).port == 8123
    assert (await proxy.resolve("old")).port == 8123
    store.legacy_engine_port.assert_awaited_once_with("old", "old")

    old.state = "stopped"
    proxy.expire = 0
    with pytest.raises(LookupError):
        await proxy.resolve("old")
    store.legacy_engine_port.assert_awaited_once_with("old", "old")


async def test_cancelled_drain_reaps_reconnect_loop_before_resume(monkeypatch):
    link = DataLink(AsyncMock(), token="shared", cluster_id=3)
    started = asyncio.Event()
    draining = asyncio.Event()
    closing = asyncio.Event()
    allow_exit = asyncio.Event()

    async def drain(_timeout):
        draining.set()
        await asyncio.Event().wait()

    async def run(_params):
        link.session = SimpleNamespace(drain=drain)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closing.set()
            await allow_exit.wait()
            link.session = None

    monkeypatch.setattr(link, "_run", run)
    await link.configure({"version": DATA_TUNNEL_VERSION})
    await asyncio.wait_for(started.wait(), 1)
    old = link.task
    suspend = asyncio.create_task(link.suspend())
    try:
        await asyncio.wait_for(draining.wait(), 1)
        suspend.cancel()
        await asyncio.wait_for(closing.wait(), 1)
        suspend.cancel()  # 退出时控制通道再次取消
        await asyncio.sleep(0)
        assert not old.done()
        allow_exit.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(suspend, 1)
        assert old.done() and link.task is None
        await link.resume()
        new = link.task
        assert new is not None and new is not old
        await link.resume()
        assert link.task is new
    finally:
        allow_exit.set()
        await asyncio.gather(suspend, return_exceptions=True)
        await link.stop()


async def test_resume_before_suspension_keeps_sqlite_connection(tmp_path):
    store = TaskStore(str(tmp_path / "tasks.sqlite"))
    await store.init()
    agent = NodeAgent(store, {"fake": AsyncMock()})
    original = store._engine
    try:
        await agent.resume_after_upgrade()
        assert store._engine is original
    finally:
        await store.close()
