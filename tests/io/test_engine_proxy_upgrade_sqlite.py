"""验证升级暂停和恢复期间节点对本地 SQLite 任务库的访问。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from llmpod.apps.node.agent import NodeAgent
from llmpod.apps.node.agent_store import TaskStore
from llmpod.apps.node.engine_proxy import EngineProxyService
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
