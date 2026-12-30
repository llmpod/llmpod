"""基准测试路由契约：路径注册 / 统一响应 / 细门权限 / 开关关闭时的行为 / 通知时序。

HTTP 层只验路由、依赖链、Result 契约与鉴权——不验业务逻辑（那在 service 的测试里）。

需要一条真实 run 行的用例（通知时序）走真实的服务函数 + FakeSession：路由上的
``response_model`` 在定义时就绑定了真实的 Out 模型，假造的行过不了响应校验，所以
不造假行，而是让服务函数真造一条完整的出来。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from llmpod.app import app
from llmpod.apps.webserver.auth import deps as auth_deps
from llmpod.apps.webserver.auth.deps import get_current_user
from llmpod.db import get_db
from llmpod.models import ModelEndpoint, Route, RouteBinding
from tests.integration._fakes import FakeSession, admin_session

BASE = "/api/v1/admin/benchmarks"

# (方法, 路径, 请求体)
ENDPOINTS = [
    ("GET", f"{BASE}/models", None),
    ("POST", f"{BASE}/runs", {"model_id": 1, "mode": "fixed", "fixed": {"concurrency": 1, "duration_seconds": 5}}),
    ("GET", f"{BASE}/runs", None),
    ("GET", f"{BASE}/runs/1", None),
    ("GET", f"{BASE}/runs/1/intervals", None),
    ("POST", f"{BASE}/runs/1/stop", None),
    ("POST", f"{BASE}/runs/1/delete", None),
    ("GET", f"{BASE}/runs/1/report", None),
]


class PermissionSwitch:
    """按 (resource, action) 决定放行与否的权限检查替身。"""

    def __init__(self) -> None:
        self.allowed: set[tuple[str, str]] = set()

    async def __call__(self, db, user_id, scope, resource, action):
        return (resource, action) in self.allowed


class RecordingSession(FakeSession):
    """FakeSession + 记下 commit / refresh 的调用（验证「提交之后才通知」的时序）。

    ``refresh`` 顺带模拟真实数据库的行为：把 server_default 生成的时间戳补到对象上
    （FakeSession 的 refresh 是空操作；而路由正是靠 refresh 拿到 created_at / updated_at
    再序列化的，见 publishes.py 的同款注释）。
    """

    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._events = events

    async def commit(self):
        self._events.append("commit")

    async def refresh(self, obj, *args, **kwargs):
        self._events.append("refresh")
        now = datetime.now(timezone.utc)
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = now


def _seed_target_model(db: FakeSession) -> None:
    """一条可压的已发布文本模型（创建 run 时服务层要校验它）。"""
    db.preload(
        Route(
            id=1,
            name="bench-target",
            status="published",
            model_type="llm",
            context_length=32768,
            failover_enabled=True,
            failover_max_retries=2,
            tags=[],
        )
    )
    db.preload(RouteBinding(id=1, route_id=1, endpoint_id=11, weight=1, priority=0, enabled=True))
    db.preload(
        ModelEndpoint(
            id=11,
            name="ep-11",
            engine_type="external",
            protocol="openai",
            api_base="https://x/v1",
            served_model="m",
            context_window=None,
            health_status="healthy",
            enabled=True,
        )
    )


async def _existing_run(status: str = "queued") -> tuple[FakeSession, object]:
    """直接用服务函数造一条 run 并放进会话（模拟「库里已有这么一行」）。

    真实库里读出来的行时间戳一定有；这里没经过路由的 refresh，手动补上。
    """
    from llmpod.apps.manager.benchmark.contract import CreateBenchmarkRunRequest
    from llmpod.apps.manager.benchmark import benchmark_service as svc

    db = FakeSession()
    _seed_target_model(db)
    run, _ = await svc.create_benchmark_run(
        db, body=CreateBenchmarkRunRequest(model_id=1, mode="fixed"), created_by_user_id=1, created_by_username="a"
    )
    run.status = status
    now = datetime.now(timezone.utc)
    run.created_at = now
    run.updated_at = now
    return db, run


@pytest.fixture
async def plain_user(client, monkeypatch):
    """平台域、非超管的登录用户；权限检查由 PermissionSwitch 决定。"""
    switch = PermissionSwitch()
    monkeypatch.setattr(auth_deps, "user_has_permission", switch)
    app.dependency_overrides[get_current_user] = lambda: admin_session(
        is_superuser=False, role_codes=["plain"], role_ids=[99]
    )
    client.switch = switch
    return client


class TestRegistration:
    def test_all_eight_operations_are_registered(self, admin_client):
        paths = app.openapi()["paths"]
        found = {path: set(methods) for path, methods in paths.items() if "/admin/benchmarks" in path}
        for method, url, _body in ENDPOINTS:
            path = url.replace("/runs/1", "/runs/{run_id}")
            assert path in found, f"未注册: {path}"
            assert method.lower() in found[path], f"{path} 缺 {method}"
        assert sum(len(m) for m in found.values()) == len(ENDPOINTS)

    def test_only_get_and_post_are_used(self, admin_client):
        paths = app.openapi()["paths"]
        verbs = {m for path, methods in paths.items() if "/admin/benchmarks" in path for m in methods}
        assert verbs <= {"get", "post"}


class TestPermissionGate:
    async def test_every_endpoint_denies_without_its_permission(self, plain_user):
        """没有对应权限的平台用户：每个端点都是 403。"""
        for method, url, body in ENDPOINTS:
            resp = await plain_user.request(method, url, json=body)
            assert resp.status_code == 403, f"{method} {url} 返回 {resp.status_code}"
            assert resp.json()["code"] == 403

    async def test_read_permission_opens_only_read_endpoints(self, plain_user):
        plain_user.switch.allowed = {("benchmark", "read")}
        resp = await plain_user.get(f"{BASE}/runs/1")
        assert resp.status_code == 404  # 放行到业务层：记录不存在
        resp = await plain_user.post(f"{BASE}/runs/1/stop")
        assert resp.status_code == 403

    async def test_run_permission_does_not_imply_stop(self, plain_user):
        """发起与停止分权：只有发起权限的人不能叫停。"""
        plain_user.switch.allowed = {("benchmark", "run")}
        resp = await plain_user.post(f"{BASE}/runs/1/stop")
        assert resp.status_code == 403

    async def test_superuser_passes_every_gate(self, admin_client):
        """超管短路权限校验：读端点放行到业务层。"""
        resp = await admin_client.get(f"{BASE}/runs/1")
        assert resp.status_code == 404
        assert "不存在" in resp.json()["message"]


class TestContract:
    async def test_not_found_is_a_result_envelope(self, admin_client):
        resp = await admin_client.get(f"{BASE}/runs/999999")
        body = resp.json()
        assert resp.status_code == 404
        assert body["code"] == 404
        assert "不存在" in body["message"]
        assert body["error_code"] == "NOT_FOUND"


class TestDisabledSwitch:
    async def test_create_is_rejected_when_executor_is_not_installed(self, admin_client, monkeypatch):
        """总开关关闭（执行器未安装）：创建被明确拒绝，不会留下一条没人领的排队记录。"""
        from llmpod.apps.manager.benchmark import executor as ex

        monkeypatch.setattr(ex, "_executor", None)
        resp = await admin_client.post(f"{BASE}/runs", json={"model_id": 1, "mode": "fixed"})
        body = resp.json()
        assert resp.status_code == 422  # 仓库约定：LLMPodValidationError → 422
        assert body["error_code"] == "VALIDATION_ERROR"
        assert "未开启" in body["message"]

    async def test_create_rejects_overlong_idempotency_key(self, admin_client, monkeypatch):
        """幂等键超过列宽：拒绝而不是截断（截断会让不同的键撞成同一个）。"""
        from llmpod.apps.manager.benchmark import executor as ex

        monkeypatch.setattr(ex, "_executor", ex.BenchmarkExecutor())
        resp = await admin_client.post(
            f"{BASE}/runs",
            json={"model_id": 1, "mode": "fixed"},
            headers={"Idempotency-Key": "k" * 65},
        )
        body = resp.json()
        assert resp.status_code == 422
        assert "Idempotency-Key" in body["message"]

    async def test_create_with_missing_model_is_validation_error_not_not_found(self, admin_client, monkeypatch):
        """创建时模型不存在是校验失败，不是 404：NOT_FOUND 只留给「run 不存在」。

        前端按 error_code 分支，这组创建校验（模型不存在 / 未发布 / 类别不支持）要落到
        同一个码上。走真实的服务函数：会话里没有这个模型。
        """
        from llmpod.apps.manager.benchmark import executor as ex

        monkeypatch.setattr(ex, "_executor", ex.BenchmarkExecutor())
        app.dependency_overrides[get_db] = lambda: FakeSession()
        resp = await admin_client.post(f"{BASE}/runs", json={"model_id": 999999, "mode": "fixed"})
        body = resp.json()
        assert resp.status_code == 422
        assert body["error_code"] == "VALIDATION_ERROR"
        assert "模型不存在" in body["message"]


class TestExecutorNotification:
    """路由与执行器之间的进程内事件：什么时候通知、通知前是否已提交。"""

    @pytest.fixture
    def executor(self, monkeypatch):
        from llmpod.apps.manager.benchmark import executor as ex

        instance = ex.BenchmarkExecutor()
        notified: list[str] = []
        monkeypatch.setattr(instance, "notify_run_created", lambda: notified.append("created"))
        monkeypatch.setattr(instance, "notify_stopping", lambda: notified.append("stopping"))
        monkeypatch.setattr(ex, "_executor", instance)
        return notified

    async def test_create_commits_before_waking_executor(self, admin_client, monkeypatch, executor):
        """落库提交之后才唤醒执行器：它醒来领取时这一行一定已经可见。"""
        events: list[str] = []
        db = RecordingSession(events)
        _seed_target_model(db)
        app.dependency_overrides[get_db] = lambda: db
        resp = await admin_client.post(
            f"{BASE}/runs", json={"model_id": 1, "mode": "fixed", "fixed": {"concurrency": 1, "duration_seconds": 5}}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == "queued"
        assert events == ["commit", "refresh"]
        assert executor == ["created"]  # 通知排在 commit / refresh 之后

    async def test_stop_running_run_notifies_executor(self, admin_client, monkeypatch, executor):
        """running → stopping：通知执行器取消在途请求。"""
        seed, _run = await _existing_run(status="running")
        app.dependency_overrides[get_db] = lambda: seed
        resp = await admin_client.post(f"{BASE}/runs/1/stop")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == "stopping"
        assert executor == ["stopping"]

    @pytest.mark.parametrize("status", ["stopping", "completed", "stopped", "failed"])
    async def test_stop_when_already_stopping_or_terminal_does_not_notify(
        self, admin_client, monkeypatch, executor, status
    ):
        seed, _run = await _existing_run(status=status)
        app.dependency_overrides[get_db] = lambda: seed
        resp = await admin_client.post(f"{BASE}/runs/1/stop")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == status  # 原样返回，不报错
        assert executor == []

    async def test_stop_queued_run_finishes_without_notifying(self, admin_client, monkeypatch, executor):
        """排队中的 run 直接结束：没有在途请求要取消，不需要通知执行器。"""
        seed, _run = await _existing_run(status="queued")
        app.dependency_overrides[get_db] = lambda: seed
        resp = await admin_client.post(f"{BASE}/runs/1/stop")
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == "stopped"
        assert executor == []


class TestEndToEndOverHttp:
    """经真实 HTTP 路由走一遍：创建 → 详情 → 窗口 → 报告 → 停止 → 删除。

    执行器只是装上、不真跑（循环没有启动），所以状态只随接口调用变化。
    """

    async def test_lifecycle_with_fake_db(self, admin_client, monkeypatch):
        from llmpod.apps.manager.benchmark import executor as ex

        db = RecordingSession([])
        _seed_target_model(db)
        app.dependency_overrides[get_db] = lambda: db

        monkeypatch.setattr(ex, "_executor", ex.BenchmarkExecutor())  # 开关开着，但不真跑

        created = await admin_client.post(
            f"{BASE}/runs", json={"model_id": 1, "mode": "fixed", "fixed": {"concurrency": 2, "duration_seconds": 30}}
        )
        assert created.status_code == 200, created.text
        run_id = created.json()["data"]["id"]

        detail = await admin_client.get(f"{BASE}/runs/{run_id}")
        assert detail.status_code == 200
        data = detail.json()["data"]
        assert data["status"] == "queued"
        assert data["config"]["fixed"]["concurrency"] == 2
        assert data["model_snapshot"]["route_id"] == 1
        assert data["intervals"] == []
        assert "idempotency_key" not in data

        listed = await admin_client.get(f"{BASE}/runs")
        assert listed.status_code == 200
        assert listed.json()["data"]["total"] == 1

        intervals = await admin_client.get(f"{BASE}/runs/{run_id}/intervals")
        assert intervals.status_code == 200
        assert intervals.json()["data"] == []

        report = await admin_client.get(f"{BASE}/runs/{run_id}/report")
        assert report.status_code == 200, report.text
        body = report.json()["data"]
        assert body["run"]["id"] == run_id
        assert len(body["definitions"]) >= 8
        assert body["incomplete"] is False

        blocked = await admin_client.post(f"{BASE}/runs/{run_id}/delete")
        assert blocked.status_code == 409  # 还在排队：先停止再删

        stopped = await admin_client.post(f"{BASE}/runs/{run_id}/stop")
        assert stopped.json()["data"]["status"] == "stopped"

        deleted = await admin_client.post(f"{BASE}/runs/{run_id}/delete")
        assert deleted.status_code == 200
        assert (await admin_client.get(f"{BASE}/runs/{run_id}")).status_code == 404
