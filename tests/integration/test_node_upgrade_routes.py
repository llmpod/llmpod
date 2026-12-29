"""节点升级/注销端点集成测试：守卫、通知路径、批量下发、版本可见性。

遵循 stub 范式（get_db 覆盖 FakeSession / 鉴权覆盖 admin_session /
dispatch monkeypatch 路由模块命名空间符号）。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

from httpx import AsyncClient
import pytest

import llmpod
from llmpod.app import app
from _fakes import FakeSession, admin_session

from llmpod.apps.webserver.auth.deps import get_current_user
from llmpod.config.constants import InstanceStatus, NodeStatus
from llmpod.core.exceptions import ErrorCode
from llmpod.tunnel.schemas.cleanup import NodeCleanupReport, UninstallAck
from llmpod.db import get_db
from llmpod.models.gpu import Gpu
from llmpod.models.instance import Instance
from llmpod.models.node import Node
from llmpod.models.model_deployment import ModelDeployment
from llmpod.models.model import Model
from llmpod.models.node_model import NodeModel
from llmpod.models.task import Task

_admin = admin_session()


@pytest.fixture(autouse=True)
def audit_writer(monkeypatch):
    # 审计不走路由的 get_db 依赖，须单独隔离独立会话。
    writer = AsyncMock()
    monkeypatch.setattr("llmpod.services.audit_service._write_audit", writer)
    return writer


def _node(node_id="n1", version=None, status=NodeStatus.ONLINE) -> Node:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    return Node(
        id=node_id,
        cluster_id=1,
        hostname="h1",
        network_mode="direct",
        ip="10.0.0.1",
        status=status,
        version=version,
        capabilities=[],
        created_at=now,
        updated_at=now,
    )


def _instance(node_id="n1", status=InstanceStatus.RUNNING, iid="inst-1") -> Instance:
    return Instance(instance_id=iid, deployment_id="d1", rank=0, assigned_node=node_id, status=status, spec={})


def _db(session):
    """依赖覆盖用生成器工厂（FastAPI 依赖要的是函数，不是 context manager）。"""

    async def _gen():
        yield session

    return _gen


def _setup(client_fixture, session, monkeypatch):
    app.dependency_overrides[get_db] = _db(session)
    app.dependency_overrides[get_current_user] = lambda: _admin


class _FakeUpgradeChannel:
    """dispatch.send_node_upgrade 的 channel 替身：捕获出站通知。"""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []

    async def send_notification(self, method: str, params: dict):
        self.sent.append((method, params))


def _fake_hub(monkeypatch, dispatch_mod):
    """把 dispatch._require_node 指到假 channel（send_node_upgrade 的真实策略链可跑通）。"""
    from llmpod.tunnel.core.hub import Hub
    from llmpod.tunnel.schemas import NodeReport

    channel = _FakeUpgradeChannel()
    hub = Hub()
    node = hub.register("n1", channel, NodeReport(version="0.0.1", capabilities=["docker"]))

    @asynccontextmanager
    async def upgrade_db():
        yield object()

    monkeypatch.setattr(dispatch_mod, "_require_node", lambda node_id: (hub, node))
    monkeypatch.setattr(dispatch_mod, "get_db_context", upgrade_db)
    monkeypatch.setattr(dispatch_mod.node_upgrade_service, "reserve_upgrade", AsyncMock(return_value="manual"))
    return channel


class TestUpgradeEndpoint:
    async def test_upgrade_node_not_found(self, client: AsyncClient):
        session = FakeSession()
        _setup(client, session, None)
        response = await client.post("/api/v1/admin/nodes/nope/upgrade")
        assert response.status_code == 404
        assert response.json()["error_code"] == ErrorCode.NOT_FOUND.value

    async def test_upgrade_offline_node(self, client: AsyncClient, monkeypatch):
        from llmpod.apps.manager import dispatch

        monkeypatch.setattr(dispatch, "node_online", lambda nid: False)
        session = FakeSession()
        session.preload(_node(version="0.0.1"))
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/upgrade")
        data = response.json()["data"]
        assert data["dispatched"] is False and "不在线" in data["reason"]

    async def test_upgrade_up_to_date(self, client: AsyncClient, monkeypatch):
        from llmpod.apps.manager import dispatch

        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)
        session = FakeSession()
        session.preload(_node(version=llmpod.__version__))
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/upgrade")
        data = response.json()["data"]
        assert data["dispatched"] is False and "不落后" in data["reason"]

    async def test_upgrade_dispatched(self, client: AsyncClient, monkeypatch):
        from llmpod.apps.manager import dispatch
        from llmpod.services.version_service import official_image_ref

        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)
        channel = _fake_hub(monkeypatch, dispatch)
        session = FakeSession()
        session.preload(_node(version="0.0.1"))
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/upgrade")
        data = response.json()["data"]
        assert data["dispatched"] is True and data["reason"] is None
        assert dispatch.node_upgrade_service.reserve_upgrade.await_args.kwargs == {"auto": False}
        # 真实策略链跑通：官方镜像 + 当前版本推导（无部署配置）
        assert channel.sent == [
            (
                "$node_upgrade",
                {"target_version": llmpod.__version__, "image_ref": official_image_ref()},
            )
        ]


class TestUpgradeBatch:
    async def test_batch_defaults_to_outdated_online(self, client: AsyncClient, monkeypatch):
        """缺省全量：只对在线落后节点下发。"""
        from llmpod.apps.manager import dispatch

        online = {"n1", "n2"}
        monkeypatch.setattr(dispatch, "node_online", lambda nid: nid in online)
        _fake_hub(monkeypatch, dispatch)
        session = FakeSession()
        session.preload(_node("n1", version="0.0.1"))  # 在线落后 → 下发
        session.preload(_node("n2", version=llmpod.__version__))  # 在线同版 → 跳过
        session.preload(_node("n3", version="0.0.1", status=NodeStatus.OFFLINE))  # 离线 → 跳过
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/upgrade-batch", json={})
        data = response.json()["data"]
        assert data["dispatched_count"] == 1
        assert dispatch.node_upgrade_service.reserve_upgrade.await_args.kwargs == {"auto": False}
        by_id = {i["id"]: i for i in data["items"]}
        assert by_id["n1"]["dispatched"] is True
        assert by_id["n2"]["dispatched"] is False
        assert by_id["n3"]["dispatched"] is False and "不在线" in by_id["n3"]["reason"]

    async def test_batch_explicit_ids_missing_404(self, client: AsyncClient):
        session = FakeSession()
        _setup(client, session, None)
        response = await client.post("/api/v1/admin/nodes/upgrade-batch", json={"node_ids": ["ghost"]})
        assert response.status_code == 404

    async def test_batch_empty_ids_rejected(self, client: AsyncClient):
        """显式空列表 ≠ 缺省全量：拒绝（防「没勾选」传 [] 被解释成全集群升级）。"""

        session = FakeSession()
        session.preload(_node("n1", version="0.0.1"))
        _setup(client, session, None)
        response = await client.post("/api/v1/admin/nodes/upgrade-batch", json={"node_ids": []})
        assert response.status_code == 422
        assert "node_ids" in response.json()["message"]
        assert response.json()["error_code"] == ErrorCode.VALIDATION_ERROR.value


class TestDeleteEndpoint:
    @pytest.mark.parametrize("selector", [None, {"node_id": "n1"}, {"node_ids": ["n2", "n1"]}, {"gpu_uuids": ["gpu1"]}])
    async def test_udocker_deployment_blocks_delete(self, client, monkeypatch, selector):
        session = FakeSession()
        node = _node()
        node.capabilities = ["udocker", "udocker_uninstall"]
        session.preload(node)
        session.preload(Gpu(uuid="gpu1", node_id="n1"))
        session.preload(ModelDeployment(deployment_id="d1", cluster_id=1, name="Qwen", spec={"gpu_selector": selector}))
        if selector is None:
            session.preload(_instance(status=InstanceStatus.STOPPED))
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/delete")
        assert response.status_code == 409 and "Qwen" in response.text
        assert session.all(Node) == [node]

    @pytest.mark.parametrize("outcome", ["offline", "legacy", "timeout", "failure", "success"])
    async def test_udocker_delete_requires_ack(self, client, monkeypatch, outcome, audit_writer, caplog):
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        session = FakeSession()
        node = _node()
        node.capabilities = ["udocker"] if outcome == "legacy" else ["udocker", "udocker_uninstall"]
        session.preload(node)
        _setup(client, session, monkeypatch)
        send = AsyncMock(
            return_value=UninstallAck(cleaned=outcome == "success"),
            side_effect=TimeoutError if outcome == "timeout" else None,
        )
        tombstone = AsyncMock()
        monkeypatch.setattr(dispatch, "node_online", lambda nid: outcome != "offline")
        monkeypatch.setattr(dispatch, "uninstall_node", send)
        monkeypatch.setattr(node_service, "set_node_tombstone", tombstone)
        response = await client.post("/api/v1/admin/nodes/n1/delete")
        if outcome == "success":
            assert response.status_code == 200 and response.json()["data"]["cleaned"]
            tombstone.assert_awaited_once_with("n1")
            audit_writer.assert_awaited_once()
            row = audit_writer.await_args.args[0]
            assert (row.action, row.resource_id, row.result) == ("delete", "n1", "success")
            assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
        else:
            assert response.status_code == 409
            assert session.all(Node) == [node]
            tombstone.assert_not_awaited()
        assert send.await_count == int(outcome not in {"offline", "legacy"})
        if send.await_count:
            assert send.await_args.kwargs["cleanup"] is None

    @pytest.mark.parametrize("models,images", [(True, False), (False, True), (True, True)])
    async def test_optional_cleanup_only_scopes_current_downloads(self, client, monkeypatch, models, images):
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        session = FakeSession()
        node = session.preload(_node())
        node.capabilities = ["udocker", "udocker_uninstall", "udocker_cleanup"]
        for mid, source, local_dir in [
            (1, "hf", "/store/a"),
            (2, "node", "/store/manual"),
            (3, "modelscope", "/store/shared"),
            (4, "node", "/store/shared/other"),
        ]:
            session.preload(Model(id=mid, source=source))
            session.preload(NodeModel(model_id=mid, node_id="n1", status="present", local_dir=local_dir))
        other = session.preload(NodeModel(model_id=1, node_id="other", status="present", local_dir="/store/b"))
        session.preload(Task(id="old", node_id="n1"))
        other_task = session.preload(Task(id="keep", node_id="other"))
        _setup(client, session, monkeypatch)
        report = NodeCleanupReport(models_removed=int(models), images_retained=int(images))
        send = AsyncMock(return_value=UninstallAck(cleaned=True, cleanup=report))
        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)
        monkeypatch.setattr(dispatch, "uninstall_node", send)
        monkeypatch.setattr(node_service, "set_node_tombstone", AsyncMock())
        response = await client.post(
            "/api/v1/admin/nodes/n1/delete", params={"delete_models": models, "delete_images": images}
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["cleanup"] == report.model_dump()
        cleanup = send.await_args.kwargs["cleanup"]
        assert cleanup.node_id == "n1" and cleanup.images is images
        assert cleanup.model_dirs == ({1: "/store/a", 3: "/store/shared"} if models else None)
        assert set(cleanup.protected_dirs) == ({"/store/manual", "/store/shared/other"} if models else set())
        assert session.all(NodeModel) == [other] and len(session.all(Model)) == 4
        assert session.all(Task) == [other_task]
        assert not session.all(Node)

    @pytest.mark.parametrize("case", ["force", "offline", "old", "docker", "no_report"])
    async def test_cleanup_cannot_silently_fall_back_to_plain_delete(self, client, monkeypatch, case):
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        session = FakeSession()
        node = session.preload(_node())
        node.capabilities = ["udocker", "udocker_uninstall", "udocker_cleanup"]
        if case == "old":
            node.capabilities.remove("udocker_cleanup")
        elif case == "docker":
            node.capabilities = ["docker"]
        _setup(client, session, monkeypatch)
        send = AsyncMock(return_value=UninstallAck(cleaned=True))
        tombstone = AsyncMock()
        monkeypatch.setattr(dispatch, "uninstall_node", send)
        monkeypatch.setattr(dispatch, "node_online", lambda nid: case not in ("offline", "force"))
        monkeypatch.setattr(node_service, "set_node_tombstone", tombstone)
        response = await client.post(
            "/api/v1/admin/nodes/n1/delete", params={"force": case == "force", "delete_images": True}
        )
        assert response.status_code == 409 and session.all(Node) == [node]
        tombstone.assert_not_awaited()
        assert send.await_count == int(case == "no_report")

    @pytest.mark.parametrize("docker", [True, False])
    async def test_delete_all_requests_downloads_and_installation(self, client, monkeypatch, docker):
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        session = FakeSession()
        node = session.preload(_node())
        node.capabilities = (
            ["docker", "docker_cleanup"]
            if docker
            else ["udocker", "udocker_uninstall", "udocker_cleanup", "udocker_purge"]
        )
        session.preload(Model(id=3, source="hf"))
        session.preload(NodeModel(model_id=3, node_id="n1", status="present", local_dir="/store/m"))
        _setup(client, session, monkeypatch)
        report = NodeCleanupReport(models_removed=1, warnings=["已保留外部目录"])
        send = AsyncMock(return_value=UninstallAck(cleaned=True, cleanup=report))
        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)
        monkeypatch.setattr(dispatch, "uninstall_node", send)
        monkeypatch.setattr(node_service, "set_node_tombstone", AsyncMock())
        response = await client.post("/api/v1/admin/nodes/n1/delete?delete_all=true")
        assert response.status_code == 200, response.text
        assert response.json()["data"]["cleanup"] == report.model_dump()
        command = send.await_args.kwargs
        assert command["docker"] is docker
        assert command["cleanup"].purge and command["cleanup"].images
        assert command["cleanup"].model_dirs == {3: "/store/m"}
        assert not session.all(Node)

    @pytest.mark.parametrize("caps", [["docker"], ["udocker", "udocker_uninstall", "udocker_cleanup"]])
    async def test_legacy_node_does_not_receive_delete_all(self, client, monkeypatch, caps):
        from llmpod.apps.manager import dispatch

        session = FakeSession()
        node = session.preload(_node())
        node.capabilities = caps
        _setup(client, session, monkeypatch)
        send = AsyncMock()
        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)
        monkeypatch.setattr(dispatch, "uninstall_node", send)
        response = await client.post("/api/v1/admin/nodes/n1/delete?delete_all=true")
        assert response.status_code == 409 and session.all(Node) == [node]
        send.assert_not_awaited()

    @pytest.mark.parametrize("option", ["delete_models", "delete_all"])
    async def test_model_cleanup_needs_model_delete_permission(self, client, monkeypatch, option):
        from llmpod.apps.webserver.auth import deps

        _setup(client, FakeSession(), monkeypatch)
        app.dependency_overrides[get_current_user] = lambda: admin_session(is_superuser=False)

        async def authorized(db, user_id, scope, resource, action):
            return resource == "node"

        monkeypatch.setattr(deps, "user_has_permission", authorized)
        response = await client.post("/api/v1/admin/nodes/n1/delete", params={option: True})
        assert response.status_code == 403 and "model" in response.text

    async def test_delete_not_found(self, client: AsyncClient):
        session = FakeSession()
        _setup(client, session, None)
        response = await client.post("/api/v1/admin/nodes/nope/delete")
        assert response.status_code == 404

    async def test_delete_active_instances_conflict(self, client: AsyncClient):
        """未停止实例硬禁删（除 STOPPED 外任一即 409——含自愈集 CRASHED/FAILED，
        漏拦会让实例行残留指向已删节点、部署卡死在自愈循环）。"""
        for status in InstanceStatus:
            if status == InstanceStatus.STOPPED:
                continue
            session = FakeSession()
            session.preload(_node())
            session.preload(_instance(status=status))
            _setup(client, session, None)
            response = await client.post("/api/v1/admin/nodes/n1/delete")
            assert response.status_code == 409, status
            assert "未停止的推理实例" in response.json()["message"], status

    async def test_delete_offline_node_cascade(self, client: AsyncClient, monkeypatch):
        """离线节点（无活跃实例）：注销标记 + 级联删 GPU，无通知。"""
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        monkeypatch.setattr(dispatch, "node_online", lambda nid: False)
        tombstones: list[str] = []

        async def fake_tomb(node_id):
            tombstones.append(node_id)

        monkeypatch.setattr(node_service, "set_node_tombstone", fake_tomb)
        session = FakeSession()
        session.preload(_node(status=NodeStatus.OFFLINE))
        session.preload(Gpu(uuid="gpu-1", node_id="n1", index=0, name="G", arch="nvidia"))
        session.preload(_instance(status=InstanceStatus.STOPPED))  # 终态实例不拦
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/delete")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["notified"] is False and data["cleaned"] is False
        assert tombstones == ["n1"]
        assert session.all(Gpu) == []  # GPU 级联清

    async def test_delete_online_node_notifies_and_waits(self, client: AsyncClient, monkeypatch):
        """在线节点：发 decommission 通知，等 WS 断（node_online 翻 False）→ cleaned=True。"""
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        state = {"online": True}
        monkeypatch.setattr(dispatch, "node_online", lambda nid: state["online"])
        sent: list[str] = []

        async def fake_send(node_id):
            sent.append(node_id)
            state["online"] = False  # 模拟 node rm -f 自己 → WS on_close

        monkeypatch.setattr(dispatch, "send_node_decommission", fake_send)

        async def fake_tomb(node_id):
            pass

        monkeypatch.setattr(node_service, "set_node_tombstone", fake_tomb)
        monkeypatch.setattr(node_service, "_DECOMMISSION_WAIT_SECONDS", 0.2)
        session = FakeSession()
        session.preload(_node())
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/delete")
        data = response.json()["data"]
        assert data == {"id": "n1", "deleted": True, "notified": True, "cleaned": True, "deleted_deployments": []}
        assert sent == ["n1"]

    async def test_delete_online_node_timeout_continues(self, client: AsyncClient, monkeypatch):
        """WS 一直不断（自清理失败）：超时也继续删，cleaned=False（注销标记兜底拦重连）。"""
        from llmpod.apps.manager import dispatch
        from llmpod.services import node_service

        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)  # 永在线
        monkeypatch.setattr(node_service, "_DECOMMISSION_WAIT_SECONDS", 0.05)

        async def fake_send(node_id):
            pass

        monkeypatch.setattr(dispatch, "send_node_decommission", fake_send)

        async def fake_tomb(node_id):
            pass

        monkeypatch.setattr(node_service, "set_node_tombstone", fake_tomb)
        session = FakeSession()
        session.preload(_node())
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/delete")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["notified"] is True and data["cleaned"] is False


class TestForceRemove:
    """注销接口的 force=true：机器报废时唯一出口——不看实例状态、连带删部署、只允许离线节点。"""

    @staticmethod
    def _fake_orch(monkeypatch, cancelled: list[str], released: list[str]):
        class _Orch:
            async def request_cancel(self, deployment_id):
                cancelled.append(deployment_id)

            async def await_deploy(self, deployment_id, timeout=30.0):
                pass

            async def release_vram(self, deployment_id):
                released.append(deployment_id)

        monkeypatch.setattr("llmpod.apps.manager.deployment.orchestrator.get_orchestrator", lambda: _Orch())

    async def test_force_remove_not_found(self, client: AsyncClient):
        session = FakeSession()
        _setup(client, session, None)
        response = await client.post("/api/v1/admin/nodes/nope/delete?force=true")
        assert response.status_code == 404

    async def test_force_remove_rejects_online_node(self, client: AsyncClient, monkeypatch):
        """在线节点拒绝（409）：机器还活着时走正常注销，让节点清理容器与数据卷。"""
        from llmpod.apps.manager import dispatch

        monkeypatch.setattr(dispatch, "node_online", lambda nid: True)
        session = FakeSession()
        session.preload(_node(status=NodeStatus.ONLINE))
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/delete?force=true")
        assert response.status_code == 409
        assert "仍在线" in response.json()["message"]

    async def test_force_remove_cascades_deployments(self, client: AsyncClient, monkeypatch):
        """离线节点 + 运行中实例：不看实例状态直接删，连带级联删部署（正常注销此时 409）。"""
        from llmpod.apps.manager import dispatch
        from llmpod.services import deployment_service, node_service
        from llmpod.models.node_model import NodeModel
        from llmpod.models.task import Task

        monkeypatch.setattr(dispatch, "node_online", lambda nid: False)
        cancelled: list[str] = []
        released: list[str] = []
        self._fake_orch(monkeypatch, cancelled, released)

        cascaded: list[str] = []

        async def fake_cascade(db, deployment_id):
            cascaded.append(deployment_id)

        async def fake_recompute(self):
            pass

        async def fake_tomb(node_id):
            pass

        monkeypatch.setattr(deployment_service, "delete_deployment_cascade", fake_cascade)
        monkeypatch.setattr(
            "llmpod.apps.manager.deployment.placement.PlacementService.recompute_demand", fake_recompute
        )
        monkeypatch.setattr(node_service, "set_node_tombstone", fake_tomb)
        monkeypatch.setattr(node_service, "_FORCE_CANCEL_WAIT_SECONDS", 0.01)

        session = FakeSession()
        session.preload(_node(status=NodeStatus.OFFLINE))
        session.preload(_instance(status=InstanceStatus.RUNNING, iid="inst-1"))
        session.preload(Gpu(uuid="gpu-1", node_id="n1", index=0, name="G", arch="nvidia"))
        session.preload(NodeModel(model_id=1, node_id="n1", status="present", desired_state="present"))
        session.preload(
            Task(
                id="t1",
                resource_type="MODEL_PLACEMENT",
                resource_key="model:1:n1",
                node_id="n1",
                type="ENSURE_MODEL",
                status="PENDING",
                payload={},
                attempt=1,
            )
        )
        _setup(client, session, monkeypatch)
        response = await client.post("/api/v1/admin/nodes/n1/delete?force=true")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["deleted_deployments"] == ["d1"]
        assert data["notified"] is False and data["cleaned"] is False
        assert cancelled == ["d1"] and cascaded == ["d1"] and released == ["d1"]
        assert session.all(Node) == []
        assert session.all(Gpu) == []
        assert session.all(NodeModel) == []
        assert session.all(Task) == []


class TestVersionVisibility:
    async def test_tunnel_config_error_visible_in_list_and_detail(self, client, monkeypatch):
        from llmpod.tunnel.core.hub import Hub
        from llmpod.tunnel.schemas.system import DATA_TUNNEL_VERSION, NodeReport

        hub = Hub()
        monkeypatch.setattr("llmpod.apps.manager.app.node_hub", hub)
        monkeypatch.setattr("llmpod.apps.webserver.routes.admin.node.enrich_tunnel_status", AsyncMock())
        session = FakeSession()
        node = _node()
        node.network_mode = "tunnel"
        session.preload(node)
        _setup(client, session, monkeypatch)
        info = NodeReport(network_mode="tunnel", data_tunnel_version=DATA_TUNNEL_VERSION)
        live = hub.register(node.id, object(), info)
        live.tunnel_error = "请配置节点可达的 LLMPOD_PROXY_TUNNEL_URL（ws:// 或 wss://）"
        listing = await client.get("/api/v1/admin/nodes")
        detail = await client.get("/api/v1/admin/nodes/n1")
        assert listing.json()["data"]["items"][0]["tunnel_error"] == live.tunnel_error
        assert detail.json()["data"]["tunnel_error"] == live.tunnel_error

    async def test_list_nodes_carries_version_status(self, client: AsyncClient):
        """列表装配 version/version_status（落后/同版/未知三态）。"""
        session = FakeSession()
        session.preload(_node("n1", version="0.0.1"))
        session.preload(_node("n2", version=llmpod.__version__))
        session.preload(_node("n3", version=None))
        _setup(client, session, None)
        response = await client.get("/api/v1/admin/nodes")
        assert response.status_code == 200
        items = response.json()["data"]["items"]
        by_id = {i["id"]: i for i in items}
        assert by_id["n1"]["version"] == "0.0.1"
        assert by_id["n1"]["version_status"] == "outdated"
        assert by_id["n2"]["version_status"] == "ok"
        assert by_id["n3"]["version_status"] == "unknown"
