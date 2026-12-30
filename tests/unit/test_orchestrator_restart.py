"""DeploymentOrchestrator.restart 单测：原卡重新预留 VRAM + 冲突检测/force + 状态重置。

FakeSession（select.where 支持 ==/in_/AND 组合 + 逐行 delete，条件摊平复用
tests/unit/_fakes._where_conditions）+ 真实 ResourceLedger + 种子
Gpu/Model/ModelDeployment/Instance。覆盖：成功重预留+重置、原卡被占→Conflict(occupied)、
force 抢占、非 stopped/failed 拒绝、原卡离线拒绝、节点目录模型实例落点不在绑定节点时清规划重排。
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.orchestrator import DeploymentOrchestrator
from llmpod.apps.manager.deployment.schemas import InstanceSpec
from llmpod.core.exceptions import Conflict, LLMPodValidationError
from llmpod.apps.manager.deployment.models import DeploymentGpuAssignment
from llmpod.models.gpu import Gpu
from llmpod.models.instance import Instance
from llmpod.models.model import Model
from llmpod.models.model_deployment import ModelDeployment
from llmpod.models.node_model import NodeModel
from llmpod.models.node import Node
from tests.unit._fakes import _where_conditions


class FakeSession:
    def __init__(self):
        self._store: dict = {}
        self._staged: list = []
        self._counters: dict = {}

    def preload(self, obj):
        self._store.setdefault(type(obj), {})[self._pk(obj)] = obj
        return obj

    def all(self, cls):
        return list(self._store.get(cls, {}).values())

    def _pk(self, obj):
        pk = list(obj.__table__.primary_key.columns)
        return getattr(obj, pk[0].key, None) if pk else None

    async def get(self, cls, pk):
        return self._store.get(cls, {}).get(pk)

    def add(self, obj):
        self._staged.append(obj)

    async def flush(self):
        for obj in self._staged:
            cls = type(obj)
            pk = self._pk(obj)
            if pk is None and hasattr(obj, "id"):
                n = self._counters.get(cls, 0) + 1
                self._counters[cls] = n
                obj.id = n
                pk = n
            self._store.setdefault(cls, {})[pk] = obj
        self._staged = []

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, *_a, **_k):
        pass

    async def execute(self, stmt):
        # 字面量 delete()：按表名反查类，等值/IN where 匹配的行从 store 移除
        # （delete_assignments 等已转批量 DML）
        from sqlalchemy.sql.dml import Delete

        if isinstance(stmt, Delete):
            table = stmt.table
            cls = next(
                (c for c in self._store if getattr(getattr(c, "__table__", None), "name", "") == table.name),
                None,
            )
            if cls is not None:
                store = self._store.get(cls, {})
                wc = stmt.whereclause
                if wc is not None and hasattr(wc, "left") and hasattr(wc.left, "key"):
                    right = wc.right
                    val = getattr(right, "effective_value", None) or getattr(right, "value", right)
                    if isinstance(val, (list, tuple, set)):
                        doomed = [pk for pk, o in store.items() if getattr(o, wc.left.key, None) in val]
                    else:
                        doomed = [pk for pk, o in store.items() if getattr(o, wc.left.key, None) == val]
                else:
                    doomed = list(store.keys())
                for pk in doomed:
                    store.pop(pk, None)
            return _Result([])

        entity = stmt.column_descriptions[0]["entity"] if stmt.column_descriptions else None
        objs = list(self._store.get(entity, {}).values())
        for cond in _where_conditions(stmt.whereclause):
            objs = [o for o in objs if cond(o)]
        return _Result(objs)

    async def delete(self, obj):
        for d in self._store.values():
            for k in [k for k, v in d.items() if v is obj]:
                del d[k]


class _Result:
    def __init__(self, objs):
        self._objs = list(objs)

    def scalars(self):
        return self._objs

    def scalar_one_or_none(self):
        return self._objs[0] if self._objs else None


_SPEC = InstanceSpec(
    role="full",
    tp=1,
    pp=1,
    nnodes=1,
    node_rank=0,
    rank=0,
    instance_id="i-0",
    assigned_node="n1",
    gpu_arch="nvidia",
    assigned_gpus=[0],
    assigned_gpu_uuids=["g1"],
).model_dump()


def _seed(session, status="stopped"):
    session.preload(Model(id=1, name="m", model_type="text-generation", size_gb=1.0))
    session.preload(
        ModelDeployment(
            deployment_id="dep-1",
            cluster_id=1,
            name="d",
            model_id=1,
            engine="vllm",
            status=status,
            phase="STOPPING",
            spec={
                "topology": {"tp": 1, "pp": 1, "replicas": 1, "nnodes": 1},
                "health_check": {"timeout_seconds": 60, "interval_seconds": 5},
            },
        )
    )
    session.preload(
        Instance(
            instance_id="i-0",
            deployment_id="dep-1",
            role="full",
            rank=0,
            assigned_node="n1",
            status="STOPPED",
            spec=_SPEC,
        )
    )
    session.preload(
        Gpu(
            id=1,
            uuid="g1",
            node_id="n1",
            index=0,
            name="2080Ti",
            arch="nvidia",
            total_vram_gb=22.0,
            status="online",
            spec={},
        )
    )
    # 模型已 present → restart 走 PULL_IMAGE（未 present 的部署回 STAGING_MODEL 重新分发）
    session.preload(
        NodeModel(
            model_id=1,
            node_id="n1",
            desired_state="present",
            status="present",
            model_path="/data/models/m",
            local_dir="/data/models/m",
        )
    )


@pytest.fixture
def orch(monkeypatch):
    o = DeploymentOrchestrator()
    # wake() 不依赖真实控制器单例
    monkeypatch.setattr("llmpod.apps.manager.deployment.controller.get_controller", lambda: _Ctrl())
    return o


class _Ctrl:
    def wake(self):
        pass


@pytest.fixture
def patched_db(monkeypatch, session):
    @asynccontextmanager
    async def _fake_db():
        yield session

    import llmpod.apps.manager.deployment.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "get_db_context", _fake_db)
    return session


@pytest.fixture
def session():
    return FakeSession()


def _expected_vram() -> float:
    # 整卡预留：无显式占比 → 引擎默认 0.9 × total（与 _card_reserve 同口径，非模型需求）
    return get_adapter("vllm").default_gpu_memory_utilization * 22.0


class TestRestartNodeSource:
    """节点目录模型（source=node）：重启按副本节点集合判定实例落点。

    重启默认复用原实例、不重新调度，所以先前落到没有副本的节点（历史数据/副本被删）
    只会沿错节点重跑 staging 并失败——必须清规划重排到仍有副本的节点。
    """

    def _seed_node_source(self, session, *, inst_node: str = "n1", spec_selector=None):
        """在既有 _seed 之上把模型改造成节点目录来源（副本在 n1），其余预置复用。"""
        _seed(session)
        model = session._store[Model][1]
        model.source, model.node_id = "node", "n1"
        dep = session._store[ModelDeployment]["dep-1"]
        dep.spec = {**dep.spec, "gpu_selector": spec_selector}
        if inst_node != "n1":
            inst = session._store[Instance]["i-0"]
            inst.assigned_node = inst_node
            inst.spec = {**inst.spec, "assigned_node": inst_node}

    async def test_instance_off_bound_node_replans(self, orch, patched_db):
        session = patched_db
        self._seed_node_source(session, inst_node="n2", spec_selector={"gpu_uuids": []})

        await orch.restart("dep-1", trigger="user:1")

        dep = await session.get(ModelDeployment, "dep-1")
        assert dep.status == "creating"
        assert dep.phase == "PENDING"  # 控制器只驱动 STAGING_PHASES
        # 不再注入选择器：spec 原样保留，调度池由 _plan 按副本节点集合收缩
        assert dep.spec["gpu_selector"] == {"gpu_uuids": []}
        assert session.all(Instance) == []  # 四层规划产物清空，交 _plan 重排
        assert orch.ledger.get_reserved_for_deployment("dep-1") == {}

    async def test_instance_on_bound_node_keeps_plan(self, orch, patched_db):
        session = patched_db
        self._seed_node_source(session, inst_node="n1", spec_selector={"gpu_uuids": []})

        await orch.restart("dep-1", trigger="user:1")

        dep = await session.get(ModelDeployment, "dep-1")
        assert dep.phase == "PULL_IMAGE"  # 实例落点正确 → 沿用原卡重预留
        assert dep.spec["gpu_selector"] == {"gpu_uuids": []}  # 空选择器不被改写
        inst = await session.get(Instance, "i-0")
        assert inst.assigned_node == "n1" and inst.status == "PENDING"

    async def test_dirty_selector_to_other_node_rejected(self, orch, patched_db):
        session = patched_db
        self._seed_node_source(session, inst_node="n1", spec_selector={"node_id": "n2"})

        with pytest.raises(LLMPodValidationError, match="副本"):
            await orch.restart("dep-1")
        assert (await session.get(ModelDeployment, "dep-1")).status == "stopped"


class TestRestart:
    @pytest.mark.parametrize("state", ["READY", "STOPPING", "assignment"])
    async def test_wait_for_stop_confirmation(self, orch, patched_db, state):
        _seed(patched_db)
        if state == "assignment":
            patched_db.preload(DeploymentGpuAssignment(id=1, deployment_id="dep-1"))
        else:
            patched_db.all(Instance)[0].status = state
        with pytest.raises(Conflict, match="正在停止"):
            await orch.restart("dep-1", force=True)
        assert patched_db.all(ModelDeployment)[0].status == "stopped"

    async def test_restart_reserves_and_resets(self, orch, patched_db):
        """成功：原卡重新预留 VRAM + persist assignment + status→creating/instance→PENDING/phase→PULL_IMAGE。"""
        session = patched_db
        _seed(session)
        await orch.restart("dep-1", trigger="user:1")

        dep = await session.get(ModelDeployment, "dep-1")
        assert dep.status == "creating" and dep.phase == "PULL_IMAGE"
        inst = await session.get(Instance, "i-0")
        assert inst.status == "PENDING" and inst.container_id is None
        # VRAM 已在 ledger 预留 + assignment 行已写
        assert orch.ledger.get_reserved_for_deployment("dep-1") == {"g1": pytest.approx(_expected_vram())}
        assert len(session.all(DeploymentGpuAssignment)) == 1

    async def test_restart_clears_resolved_image(self, orch, patched_db):
        """重启重置轮清空上一轮实际镜像——新一轮未起容器前详情页不能显示旧值。"""
        session = patched_db
        _seed(session)
        session._store[Instance]["i-0"].spec = {**_SPEC, "resolved_image": "registry/old:v1"}
        await orch.restart("dep-1", trigger="user:1")

        inst = await session.get(Instance, "i-0")
        assert inst.spec.get("resolved_image") is None

    async def test_restart_cpu_lane_reserves_ram(self, orch, patched_db):
        """纯 CPU 部署实例（arch=cpu、无卡号）不被缺卡号守卫误拒：按节点重预留内存。"""
        session = patched_db
        _seed(session)
        session.preload(
            Node(
                id="n1",
                cluster_id=1,
                hostname="h1",
                ip="10.0.1.5",
                status="online",
                cpu_cores=8,
                memory_gb=64.0,
            )
        )
        session._store[Instance]["i-0"].spec = InstanceSpec(
            role="full",
            tp=1,
            pp=1,
            nnodes=1,
            node_rank=0,
            rank=0,
            instance_id="i-0",
            assigned_node="n1",
            gpu_arch="cpu",
            assigned_gpus=[],
            assigned_gpu_uuids=[],
            ram_claim_gb=3.0,
        ).model_dump()

        await orch.restart("dep-1")

        assert (await session.get(ModelDeployment, "dep-1")).status == "creating"
        assert orch.ledger.get_ram_reserved_for_deployment("dep-1") == {"n1": 3.0}
        assert orch.ledger.get_reserved_for_deployment("dep-1") == {}  # 无显存预留

    async def test_restart_rejects_gpu_instance_without_card_ids(self, orch, patched_db):
        """GPU 部署实例缺卡号（旧版本行 / 从备份恢复的 spec）→ 拒绝重启。

        不能把它当纯 CPU 部署：那条路径会先 delete_assignments（显存权威来源没了，账本
        重建也算不出这笔占用），再因 ram_claim_gb 为空逐实例跳过 → 显存/内存都不预留，
        而容器仍按 gpu_arch=nvidia 下发 --gpus all 拿整机卡 → 并发部署撞同一张卡。
        """
        session = patched_db
        _seed(session)
        spec = dict(_SPEC)
        spec["assigned_gpu_uuids"] = []
        spec["assigned_gpus"] = []
        session._store[Instance]["i-0"].spec = spec

        with pytest.raises(Conflict, match="无已分配 GPU"):
            await orch.restart("dep-1")
        # 未进入重启：部署态与 assignment 都不动
        assert (await session.get(ModelDeployment, "dep-1")).status == "stopped"
        assert session.all(DeploymentGpuAssignment) == []

    async def test_restart_conflict_occupied(self, orch, patched_db):
        """原卡被别的部署占用（非 force）→ Conflict 带 occupied 明细。"""
        session = patched_db
        _seed(session)
        session.preload(
            DeploymentGpuAssignment(
                id=9,
                deployment_id="other",
                gpu_uuid="g1",
                allocated_vram_gb=8.0,
                resource_type="nvidia",
            )
        )
        # 占用方部署须为 active（stopped/failed 的残留 assignment 不阻拦重启，见 _reserve_restart）
        session.preload(
            ModelDeployment(
                deployment_id="other",
                cluster_id=1,
                name="other",
                model_id=1,
                engine="vllm",
                status="running",
                phase="RUNNING",
                spec={"topology": {"tp": 1, "pp": 1, "replicas": 1, "nnodes": 1}},
            )
        )
        with pytest.raises(Conflict) as ei:
            await orch.restart("dep-1")
        details = ei.value.details
        assert details["occupied"][0]["gpu_uuid"] == "g1"
        assert details["occupied"][0]["by"][0]["deployment_id"] == "other"
        # 冲突时不动部署态
        assert (await session.get(ModelDeployment, "dep-1")).status == "stopped"

    async def test_restart_force_overrides_conflict(self, orch, patched_db):
        """force=true：原卡被占仍强制预留（ledger 记账），重启成功。"""
        session = patched_db
        _seed(session)
        session.preload(
            DeploymentGpuAssignment(
                id=9,
                deployment_id="other",
                gpu_uuid="g1",
                allocated_vram_gb=8.0,
                resource_type="nvidia",
            )
        )
        await orch.restart("dep-1", force=True)
        assert (await session.get(ModelDeployment, "dep-1")).status == "creating"
        assert orch.ledger.get_reserved_for_deployment("dep-1") == {"g1": pytest.approx(_expected_vram())}

    async def test_restart_colocation_exemption_without_force(self, orch, patched_db):
        """共址豁免：生效占比下的预留 + 他部署声明装得下 0.9×total → 不 Conflict 不需 force。

        显式调低显存占比（实例 spec 已落盘 vram_percent=0.3）共址一张卡的部署，
        stop→start 不应撞「原卡已被其他部署占用」排他闸——那闸防的是抢卡，不是共址。
        """
        session = patched_db
        _seed(session)
        spec = dict(_SPEC)
        spec["vram_percent"] = 0.3
        session._store[Instance]["i-0"].spec = spec
        # 他部署在 g1 声明 13.2GB（= 0.6×22，running）
        session.preload(
            DeploymentGpuAssignment(
                id=9,
                deployment_id="other",
                gpu_uuid="g1",
                allocated_vram_gb=13.2,
                resource_type="nvidia",
            )
        )
        session.preload(
            ModelDeployment(
                deployment_id="other",
                cluster_id=1,
                name="other",
                model_id=1,
                engine="vllm",
                status="running",
                phase="RUNNING",
                spec={"topology": {"tp": 1, "pp": 1, "replicas": 1, "nnodes": 1}},
            )
        )

        await orch.restart("dep-1")  # 不带 force

        # 豁免通过：正常重预留 0.3×22=6.6GB（13.2+6.6=19.8 ≤ 0.9×22）
        assert (await session.get(ModelDeployment, "dep-1")).status == "creating"
        assert orch.ledger.get_reserved_for_deployment("dep-1") == {"g1": pytest.approx(0.3 * 22.0)}

    async def test_restart_colocation_envelope_exceeded_still_conflicts(self, orch, patched_db):
        """共址但信封装不下（他部署声明 + 本部署预留 > 0.9×total）→ 仍 Conflict，与原排他闸同消息。"""
        session = patched_db
        _seed(session)
        spec = dict(_SPEC)
        spec["vram_percent"] = 0.6
        session._store[Instance]["i-0"].spec = spec
        # 他部署声明 15.4GB + 本部署 0.6×22=13.2 → 28.6 > 19.8（0.9×22），豁免不成立
        session.preload(
            DeploymentGpuAssignment(
                id=9,
                deployment_id="other",
                gpu_uuid="g1",
                allocated_vram_gb=15.4,
                resource_type="nvidia",
            )
        )
        session.preload(
            ModelDeployment(
                deployment_id="other",
                cluster_id=1,
                name="other",
                model_id=1,
                engine="vllm",
                status="running",
                phase="RUNNING",
                spec={"topology": {"tp": 1, "pp": 1, "replicas": 1, "nnodes": 1}},
            )
        )

        with pytest.raises(Conflict, match="原卡已被其他部署占用，如需继续请使用强制启动"):
            await orch.restart("dep-1")

    async def test_restart_reallocates_port_taken_by_neighbor(self, orch, patched_db):
        """停止期间同节点其他部署拿走旧端口 → restart 重分到下一个空闲口（写回 spec）。"""
        session = patched_db
        _seed(session)
        # 邻居部署的 active 实例占了 n1 的 8000/8001
        session.preload(
            Instance(
                instance_id="i-other",
                deployment_id="other",
                role="full",
                rank=0,
                assigned_node="n1",
                status="RUNNING",
                spec={"port": 8000},
            )
        )
        session.preload(
            Instance(
                instance_id="i-other2",
                deployment_id="other",
                role="full",
                rank=1,
                assigned_node="n1",
                status="RUNNING",
                spec={"port": 8001},
            )
        )
        await orch.restart("dep-1")
        inst = await session.get(Instance, "i-0")
        assert inst.spec["port"] == 8002
        # 重分配同时盖章整组占口带宽（vllm=1）——消融掉盖章行此断言即红
        assert inst.spec["port_band"] == 1

    async def test_restart_rejects_non_restartable(self, orch, patched_db):
        """非 stopped/failed（如 running）→ Conflict。"""
        session = patched_db
        _seed(session, status="running")
        with pytest.raises(Conflict):
            await orch.restart("dep-1")

    async def test_restart_offline_gpu_conflict(self, orch, patched_db):
        """原卡离线 → Conflict（不可重启）。"""
        session = patched_db
        _seed(session)
        (await session.get(Gpu, 1)).status = "offline"
        with pytest.raises(Conflict):
            await orch.restart("dep-1", force=True)  # force 也救不回离线卡

    async def test_restart_from_failed_rescues_crash_log(self, orch, patched_db, monkeypatch):
        """failed 重启前先抢救崩溃现场日志。

        重试耗尽那一刻没有再下发重建，最后一个死容器一直留到用户点启动；本次重启的同名
        替换是它被销毁前唯一的取证时机。
        """
        from llmpod.apps.manager.deployment import reconciler as rec_mod

        session = patched_db
        _seed(session, status="failed")
        calls: list[list[tuple]] = []

        async def _capture(deployment_id, targets):
            calls.append(list(targets))

        monkeypatch.setattr(rec_mod, "capture_crash_logs", _capture)
        await orch.restart("dep-1")

        assert calls == [[("n1", "i-0")]]

    async def test_restart_from_stopped_skips_rescue(self, orch, patched_db, monkeypatch):
        """stopped 重启不抢救：那是计划内停止、没有崩溃现场可取，不该白跑节点 RPC。"""
        from llmpod.apps.manager.deployment import reconciler as rec_mod

        session = patched_db
        _seed(session, status="stopped")
        calls: list = []

        async def _capture(deployment_id, targets):
            calls.append(list(targets))

        monkeypatch.setattr(rec_mod, "capture_crash_logs", _capture)
        await orch.restart("dep-1")

        assert calls == []

    async def test_restart_deletes_stale_start_task(self, orch, patched_db):
        """restart 清掉上一轮的 SUCCESS START_INSTANCE task。

        修前：restart 只重置实例为 PENDING，旧 SUCCESS START task 仍在 → reconciler
        幂等短路（prev SUCCESS 不重起容器）+ 双门补写 READY，导致不建容器却标 RUNNING
        （假运行部署，/health 不通）。修后：本部署 rank 的旧 START task 被删，reconciler
        按新 cycle 重建并真实拉起容器。
        """
        from llmpod.apps.manager.tasks.task import Task
        from llmpod.models.model_deployment_replica import ModelDeploymentReplica

        session = patched_db
        _seed(session)
        # 新结构种子：有副本行 → _backfill_legacy_topology_rows 早退、不再重生成引擎实例
        # ID，键稳定可预测。键源 = 引擎实例 ID（列 model_deployment_instance_id →
        # spec.engine_instance_id → instance_id 兜底）；种子实例两者皆空 → 键为 instance:i-0:0
        session.preload(ModelDeploymentReplica(replica_id="r-0", deployment_id="dep-1", seq=0, status="PROVISIONING"))
        session.preload(
            Task(
                id="task-1",
                resource_type="INSTANCE",
                resource_key="instance:i-0:0",
                node_id="n1",
                type="START_INSTANCE",
                status="SUCCESS",
                attempt=1,
            )
        )
        await orch.restart("dep-1")

        assert not [t for t in session.all(Task) if t.resource_key == "instance:i-0:0"]

    async def test_restart_deletes_stale_stop_task(self, orch, patched_db):
        """restart 清掉上一轮的 STOP_INSTANCE task，attempt 归零重计。

        attempt 因唯一索引必须单调，不清会跨轮无限增长。与 task_ops 的「末尾连续失败数
        判超限」配合：后者根治了手动 stop/start 误触 attempt 上限（SUCCESS 不清零编号但
        也不计失败链），前者让 STOP task 的 attempt 每轮 restart 归零、语义清晰。
        """
        from llmpod.apps.manager.tasks.task import Task
        from llmpod.models.model_deployment_replica import ModelDeploymentReplica

        session = patched_db
        _seed(session)
        # 副本行使键稳定（同上）；三次 stop 累积的 STOP task（attempt 1..3，均 SUCCESS）
        session.preload(ModelDeploymentReplica(replica_id="r-0", deployment_id="dep-1", seq=0, status="PROVISIONING"))
        for i in range(1, 4):
            session.preload(
                Task(
                    id=f"stop-{i}",
                    resource_type="INSTANCE",
                    resource_key="instance:i-0:0:stop",
                    node_id="n1",
                    type="STOP_INSTANCE",
                    status="SUCCESS",
                    attempt=i,
                )
            )
        await orch.restart("dep-1")

        assert not [t for t in session.all(Task) if t.resource_key == "instance:i-0:0:stop"]


class TestRestartConvergeRace:
    """restart 与 controller converge 的竞态：状态先移出终态集合再重预留。"""

    async def test_restart_flips_creating_before_reserve(self, orch, patched_db, monkeypatch):
        """第一步短事务里置 CREATING——重预留发生时部署已不在 converge 终态集合。

        用 hooks 记录 _reserve_restart 执行时刻的 status：必须是 creating 而非 stopped。
        """
        session = patched_db
        _seed(session)
        seen: list[str] = []
        real_reserve = orch._reserve_restart

        async def _spy(db, deployment_id, instances, gpu_pool, adapter, config, model, force):
            dep = await db.get(ModelDeployment, deployment_id)
            seen.append(dep.status)
            return await real_reserve(db, deployment_id, instances, gpu_pool, adapter, config, model, force)

        monkeypatch.setattr(orch, "_reserve_restart", _spy)
        await orch.restart("dep-1", trigger="user:1")
        assert seen == ["creating"]  # 预留时已移出终态，converge 不会再对本部署释放

    async def test_restart_reserve_conflict_rolls_back_status(self, orch, patched_db):
        """重预留失败（原卡被占）→ 状态回滚为原终态 stopped，路由向用户报 409。"""
        session = patched_db
        _seed(session)
        # 原卡被其他 active 部署占用（制造非 force Conflict）
        session.preload(
            DeploymentGpuAssignment(
                id=9,
                deployment_id="dep-other",
                gpu_uuid="g1",
                allocated_vram_gb=8.0,
                resource_type="nvidia",
            )
        )
        session.preload(
            ModelDeployment(
                deployment_id="dep-other",
                cluster_id=1,
                name="other",
                model_id=1,
                engine="vllm",
                status="running",
                phase="RUNNING",
                spec={"topology": {"tp": 1, "pp": 1, "replicas": 1, "nnodes": 1}},
            )
        )
        from llmpod.core.exceptions import Conflict

        with pytest.raises(Conflict):
            await orch.restart("dep-1", trigger="user:1", force=False)
        dep = await session.get(ModelDeployment, "dep-1")
        assert dep.status == "stopped"  # 回滚到原终态


async def test_restart_ascend_refreshes_assignment_by_uuid(orch, patched_db):
    _seed(patched_db)
    gpu = patched_db.all(Gpu)[0]
    gpu.arch, gpu.name, gpu.index, gpu.driver_version = "cann", "Ascend910_9362", 1, "25.5.5"
    gpu.spec = {"ascend_phy_id": 9}
    inst = patched_db.all(Instance)[0]
    inst.spec = {**inst.spec, "gpu_arch": "cann"}
    await orch.restart("dep-1", trigger="user:1")
    assert inst.spec["assigned_gpus"] == [1]
    assert inst.spec["ascend_phy_ids"] == [9]
    assert inst.spec["target_gpu_model"] == gpu.name
    assert inst.spec["target_driver_version"] == gpu.driver_version


@pytest.fixture
def legacy_ascend(patched_db):
    """原板 SN 已离线，原实例实际挂载的 davinci1 对应 SN-chip1，展示顺序反转。"""
    db = patched_db
    _seed(db)
    dep = db.all(ModelDeployment)[0]
    dep.legacy_ascend = True
    row = db.all(Instance)[0]
    row.spec = {
        **row.spec,
        "legacy_ascend": True,
        "gpu_arch": "cann",
        "assigned_gpu_uuids": ["SN"],
        "assigned_gpus": [1],
        "target_gpu_model": "Ascend910",
        "target_driver_version": "24.1",
        "resolved_image": "private/vllm:old",
        "model_path": "/data/models/m",
        "served_model_name": "m",
    }
    board = db.all(Gpu)[0]
    board.uuid, board.index, board.arch = "SN", 1, "cann"
    board.status, board.name, board.total_vram_gb = "offline", "Ascend910", 44.0
    db.preload(Node(id="n1", capabilities=["docker"], status="online"))
    for phy_id in (0, 1):
        db.preload(
            Gpu(
                id=phy_id + 2,
                uuid=f"SN-chip{phy_id}",
                node_id="n1",
                index=1 - phy_id,
                name="Ascend910_9362",
                driver_version="25.5.5",
                arch="cann",
                total_vram_gb=22.0,
                status="online",
                spec={"ascend_phy_id": phy_id},
            )
        )
    return db


class TestLegacyAscendRestart:
    @pytest.mark.parametrize("used_gb", [0.0, 10.0])
    async def test_old_board_estimate_does_not_override_real_chip_capacity(
        self, orch, legacy_ascend, monkeypatch, used_gb
    ):
        from llmpod.apps.manager.deployment import feasibility

        monkeypatch.setattr(feasibility, "load_used_vram_by_uuid", lambda: {"SN-chip1": used_gb})
        (await legacy_ascend.get(Model, 1)).size_gb = 21
        if used_gb:
            with pytest.raises(Conflict, match="实时可用显存不足"):
                await orch.restart("dep-1", trigger="user:1")
        else:
            await orch.restart("dep-1", trigger="user:1")
            assert orch.ledger.get_reserved_for_deployment("dep-1") == {"SN-chip1": pytest.approx(_expected_vram())}

    async def test_stop_start_preserves_original_binding_and_accounts_for_real_chip(
        self, orch, legacy_ascend, monkeypatch
    ):
        import json

        from llmpod.apps.manager.deployment import orchestrator, reconciler
        from llmpod.apps.manager.deployment.schemas import DeploymentConfig
        from llmpod.apps.manager.deployment.stop import StopService
        from llmpod.core.docker_naming import LABEL_ASCEND_UUIDS

        db = legacy_ascend
        dep = await db.get(ModelDeployment, "dep-1")
        model = await db.get(Model, dep.model_id)
        row = await db.get(Instance, "i-0")

        async def confirmed_stop(self, deployment_id):
            assert deployment_id == dep.deployment_id
            row.status = "STOPPED"
            return True

        monkeypatch.setattr(StopService, "stop_instances", confirmed_stop)
        monkeypatch.setattr(reconciler, "get_db_context", orchestrator.get_db_context)
        monkeypatch.setattr(reconciler, "get_orchestrator", lambda: orch)
        for display_index in (0, 7):
            (await db.get(Gpu, 3)).index = display_index
            await orch.restart(dep.deployment_id, trigger="user:1")

            assert dep.status == "creating" and dep.phase == "PULL_IMAGE"
            assert row.status == "PENDING" and row.assigned_node == "n1"
            inst = InstanceSpec.model_validate(row.spec)
            assert dep.legacy_ascend and inst.legacy_ascend
            assert inst.assigned_gpu_uuids == ["SN"] and inst.assigned_gpus == [1]
            assert inst.ascend_chip_uuids == ["SN-chip1"]
            assert inst.tp == 1 and inst.resolved_image == "private/vllm:old"
            assert inst.target_gpu_model == "Ascend910" and inst.target_driver_version == "24.1"
            (assignment,) = db.all(DeploymentGpuAssignment)
            assert assignment.instance_id == row.instance_id and assignment.gpu_uuid == "SN-chip1"
            assert assignment.allocated_vram_gb == pytest.approx(_expected_vram())
            assert orch.ledger.get_reserved_for_deployment("dep-1") == {"SN-chip1": pytest.approx(_expected_vram())}

            config = DeploymentConfig.model_validate(dep.spec)
            payload = reconciler._start_payload(dep, model, get_adapter(dep.engine), config, inst)
            assert payload.spec.image == "private/vllm:old"
            assert json.loads(payload.spec.labels[LABEL_ASCEND_UUIDS]) == ["SN-chip1"]
            assert payload.spec.env["ASCEND_VISIBLE_DEVICES"] == "1"
            assert payload.spec.extra_devices[0] == "/dev/davinci1:/dev/davinci1:rwm"

            dep.status, dep.phase = "stopped", "STOPPING"
            await reconciler.converge_stop_deployment(dep.deployment_id)
            assert db.all(Instance) == [row]
            assert not db.all(DeploymentGpuAssignment)
            assert not orch.ledger.has_reservation(dep.deployment_id)

    @pytest.mark.parametrize("fault", ["missing", "replaced", "renumbered", "conflicting_task"])
    async def test_force_cannot_use_an_unverified_device(self, orch, legacy_ascend, fault):
        db = legacy_ascend
        row = await db.get(Instance, "i-0")
        chip = await db.get(Gpu, 3)
        if fault == "missing":
            chip.status = "offline"
        elif fault == "replaced":
            chip.uuid = "OTHER-chip1"
        elif fault == "renumbered":
            row.spec["ascend_chip_uuids"] = ["SN-chip1"]
            chip.spec = {"ascend_phy_id": 0}
            (await db.get(Gpu, 2)).spec = {"ascend_phy_id": 1}
        else:
            row.spec["legacy_ascend_conflict"] = True
        with pytest.raises(Conflict, match="昇腾"):
            await orch.restart("dep-1", force=True)
        assert (await db.get(ModelDeployment, "dep-1")).status == "stopped"
        assert row.spec["assigned_gpu_uuids"] == ["SN"] and row.spec["assigned_gpus"] == [1]
        assert not db.all(DeploymentGpuAssignment)
        assert not orch.ledger.has_reservation("dep-1")

    async def test_conflict_uses_current_chip_assignment(self, orch, legacy_ascend):
        db = legacy_ascend
        db.preload(ModelDeployment(deployment_id="other", status="running", name="other"))
        db.preload(
            DeploymentGpuAssignment(
                id=9, deployment_id="other", gpu_uuid="SN-chip1", allocated_vram_gb=8.0, resource_type="cann"
            )
        )
        with pytest.raises(Conflict) as caught:
            await orch.restart("dep-1")
        assert caught.value.details["occupied"][0]["gpu_uuid"] == "SN-chip1"
        assert (await db.get(ModelDeployment, "dep-1")).status == "stopped"

    async def test_missing_model_on_original_node_never_replans(self, orch, legacy_ascend):
        db = legacy_ascend
        model = await db.get(Model, 1)
        model.source, model.node_id = "node", "n2"
        db.all(NodeModel)[0].node_id = "n2"  # 其他节点仍保留副本，普通部署会在此清空规划并重排。
        with pytest.raises(Conflict, match="原节点的模型副本"):
            await orch.restart("dep-1", force=True)
        dep = await db.get(ModelDeployment, "dep-1")
        assert dep.status == "stopped" and dep.phase == "STOPPING"
        (row,) = db.all(Instance)
        assert row.instance_id == "i-0" and row.assigned_node == "n1"
        assert row.spec["assigned_gpu_uuids"] == ["SN"] and row.spec["assigned_gpus"] == [1]
        assert not orch.ledger.has_reservation("dep-1")
