"""存量 Docker 昇腾实例在管理端重启、节点升级及回滚后的实际资源占用。"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from llmpod.apps.manager import bootstrap
from llmpod.apps.manager.deployment import orchestrator
from llmpod.apps.manager.deployment.recovery import recover_on_startup
from llmpod.apps.manager.deployment.resource_ledger import ReservationMove, ResourceLedger
from llmpod.apps.manager.deployment.schemas import InstanceSpec
from llmpod.apps.webserver.schemas.deployment import InstanceOut, ModelDeploymentOut
from llmpod.db import pg
from llmpod.apps.manager.deployment.models import (
    DeployLog,
    DeploymentGpuAssignment,
    Instance,
    ModelDeployment,
    ModelDeploymentReplica,
)
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.models import (
    Base,
    ModelEndpoint,
    Node,
)
from llmpod.apps.manager.deployment import ascend_inventory
from llmpod.apps.manager.deployment import deployment_service
from llmpod.tunnel.schemas.system import GpuInfo

pytestmark = pytest.mark.postgres


def _board(uuid, index, physical=None):
    return GpuInfo(
        uuid=uuid,
        name="Ascend910",
        index=index,
        arch="cann",
        ascend_phy_id=physical,
        total_vram_gb=64 if physical is None else 32,
    )


BOARDS = [_board("A", 0), _board("B", 1)]
CHIPS = [_board("B-chip0", 0, 2), _board("B-chip1", 1, 3), _board("A-chip0", 2, 0), _board("A-chip1", 3, 1)]


@pytest.fixture
async def inventory(pg_engine, monkeypatch):
    tables = [
        m.__table__
        for m in (
            Node,
            Gpu,
            Instance,
            ModelDeployment,
            ModelDeploymentReplica,
            DeploymentGpuAssignment,
            ModelEndpoint,
            DeployLog,
        )
    ]
    async with pg_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    factory = async_sessionmaker(pg_engine, expire_on_commit=False)
    monkeypatch.setattr(pg, "AsyncSessionLocal", factory)
    orch = orchestrator.DeploymentOrchestrator()
    monkeypatch.setattr(orchestrator, "_orchestrator", orch)
    async with factory.begin() as db:
        db.add(Node(id="n", cluster_id=1, hostname="old", ip="10.0.0.1", capabilities=["docker"], status="online"))
        db.add(
            ModelDeployment(
                deployment_id="dep",
                name="old",
                cluster_id=1,
                model_id=1,
                engine="vllm",
                legacy_ascend=True,
                status="running",
                phase="RUNNING",
            )
        )
        inst = InstanceSpec(
            instance_id="one",
            assigned_node="n",
            gpu_arch="cann",
            legacy_ascend=True,
            assigned_gpus=[1],
            assigned_gpu_uuids=["B"],
            resolved_image="custom:v1",
            vram_percent=0.9,
        )
        db.add(
            Instance(
                instance_id="one",
                deployment_id="dep",
                assigned_node="n",
                status="READY",
                container_id="unchanged",
                spec=inst.model_dump(),
            )
        )
        db.add(
            DeploymentGpuAssignment(
                deployment_id="dep",
                instance_id="one",
                gpu_uuid="B",
                allocated_vram_gb=57.6,
                gpu_memory_utilization=0.9,
            )
        )
    await bootstrap._sync_gpu_inventory("n", BOARDS)
    await orch.ledger.rebuild_from_db()
    return factory, orch.ledger


@pytest.mark.parametrize("disconnect", [False, True])
async def test_live_devices_are_accounted_once_across_reconnect_upgrade_and_rollback(inventory, disconnect):
    factory, ledger = inventory
    assert ledger.get_reserved_for_deployment("dep") == {"B": 57.6}
    if disconnect:
        async with factory.begin() as db:
            await bootstrap.mark_node_offline("n", db)
            assert {gpu.status for gpu in (await db.execute(select(Gpu))).scalars()} == {"offline"}
            (await db.get(Node, "n")).status = "online"
    else:
        await recover_on_startup()
    # 旧板序号 1 实际只挂了 /dev/davinci1，芯片的展示序号已经变化。
    for gpus, uuid, gb in [
        (CHIPS, "A-chip1", 28.8),
        (CHIPS, "A-chip1", 28.8),
        (BOARDS, "B", 57.6),
        (CHIPS, "A-chip1", 28.8),
    ]:
        await bootstrap._sync_gpu_inventory("n", gpus)
        async with factory() as db:
            row = await db.get(Instance, "one")
            assert row.status == "READY" and row.container_id == "unchanged"
            assert row.spec["assigned_gpus"] == [1] and row.spec["assigned_gpu_uuids"] == ["B"]
            assert row.spec["resolved_image"] == "custom:v1"
            assert row.spec["ascend_chip_uuids"] == ["A-chip1"]
            assert "ascend_chip_uuids" not in InstanceOut.model_validate(row).model_dump()["spec"]
            assert "legacy_ascend" not in ModelDeploymentOut.model_fields
            assignment = (await db.execute(select(DeploymentGpuAssignment))).scalar_one()
            assert assignment.gpu_uuid == uuid and assignment.allocated_vram_gb == pytest.approx(gb)
            occupancy = await deployment_service.resolve_gpu_occupancy(db, ["B", "A-chip0", "A-chip1", "B-chip0"])
            assert list(occupancy) == [uuid]
            assert {g.uuid for g in await deployment_service.load_online_gpus(db)} == {g.uuid for g in gpus}
        assert ledger.get_reserved_for_deployment("dep") == {uuid: pytest.approx(gb)}
        assert not await ledger.reserve("new", uuid, 1, gb / 0.9)
    assert await ledger.reserve("new", "A-chip0", 28.8, 32)
    rebuild = ResourceLedger()
    await rebuild.rebuild_from_db()
    assert rebuild.get_reserved_for_deployment("dep") == {"A-chip1": pytest.approx(28.8)}


async def test_unverified_device_held_only_until_old_container_stops(inventory):
    factory, _ = inventory
    replacement = [_board("unrelated-chip0", 0, 1), _board("unrelated-chip1", 1, 2)]
    await bootstrap._sync_gpu_inventory("n", replacement)
    async with factory.begin() as db:
        assert [g.uuid for g in await deployment_service.load_online_gpus(db)] == ["unrelated-chip1"]
        assert (await db.get(Instance, "one")).container_id == "unchanged"
        await deployment_service.delete_assignments(db, "dep")
        assert len(await deployment_service.load_online_gpus(db)) == 2


async def test_rollback_with_reordered_boards_does_not_expose_busy_device(inventory):
    factory, ledger = inventory
    await bootstrap._sync_gpu_inventory("n", CHIPS)
    await bootstrap._sync_gpu_inventory("n", [_board("B", 0), _board("A", 1)])
    async with factory.begin() as db:
        assert [g.uuid for g in await deployment_service.load_online_gpus(db)] == ["B"]
        assert ledger.get_reserved_for_deployment("dep") == {"A-chip1": pytest.approx(28.8)}
        assert (await db.get(Instance, "one")).container_id == "unchanged"
    await bootstrap._sync_gpu_inventory("n", BOARDS)
    assert ledger.get_reserved_for_deployment("dep") == {"B": pytest.approx(57.6)}


async def test_commit_failure_keeps_original_reservation(inventory):
    _, ledger = inventory
    with pytest.raises(RuntimeError, match="commit failed"):
        async with ledger.remap_reservations([ReservationMove("dep", "B", "A-chip1", 28.8)]):
            raise RuntimeError("commit failed")
    assert ledger.get_reserved_for_deployment("dep") == {"B": 57.6}
    assert await ledger.reserve("new", "A-chip1", 28.8, 32)


async def test_manager_recovery_retains_legacy_staging_and_assignment(inventory):
    factory, _ = inventory
    async with factory.begin() as db:
        dep = await db.get(ModelDeployment, "dep")
        dep.status, dep.phase = "creating", "STAGING_MODEL"
    assert await recover_on_startup() == ["dep"]
    async with factory() as db:
        assert (await db.get(Instance, "one")).spec["resolved_image"] == "custom:v1"
        assert (await db.execute(select(DeploymentGpuAssignment))).scalar_one().gpu_uuid == "B"


async def test_stopped_deployment_keeps_binding_until_deleted_and_recreated(inventory):
    factory, ledger = inventory
    async with factory.begin() as db:
        (await db.get(ModelDeployment, "dep")).status = "stopped"
        row = await db.get(Instance, "one")
        row.status, row.container_id = "STOPPED", None
        await deployment_service.delete_assignments(db, "dep")
    await ledger.release("dep")
    await bootstrap._sync_gpu_inventory("n", CHIPS)
    async with factory.begin() as db:
        row = await db.get(Instance, "one")
        assert row.status == "STOPPED" and row.spec["ascend_chip_uuids"] == ["A-chip1"]
        assert row.spec["legacy_ascend"] and row.spec["resolved_image"] == "custom:v1"
        assert not ledger.has_reservation("dep")
        assert (await db.execute(select(DeploymentGpuAssignment))).first() is None
        assert len(await deployment_service.load_online_gpus(db)) == len(CHIPS)
        await deployment_service.delete_deployment_cascade(db, "dep")
    async with factory.begin() as db:
        assert await db.get(Instance, "one") is None
        assert await db.get(ModelDeployment, "dep") is None
        # 同名、同模型、同节点，重新创建后按新版实物芯片分配。
        dep = ModelDeployment(deployment_id="fresh", name="old", cluster_id=1, model_id=1, engine="vllm")
        db.add(dep)
        await db.flush()
        instance = InstanceSpec(gpu_arch="cann", assigned_node="n", assigned_gpu_uuids=["B-chip0", "B-chip1"])
        pool = await deployment_service.load_online_gpus(db)
        orchestrator._stamp_ascend_devices(instance, {g.uuid: g for g in pool})
        await ascend_inventory.mark_old_nodes(db, dep, [instance])
        assert not dep.legacy_ascend and not instance.legacy_ascend
        assert instance.assigned_gpus == [0, 1] and instance.ascend_device_ids == [2, 3]


async def test_legacy_only_for_docker_without_physical_ids(inventory):
    factory, _ = inventory
    async with factory.begin() as db:
        db.add(Node(id="native", cluster_id=1, hostname="native", ip="10.0.0.2", capabilities=["udocker"]))
        dep = ModelDeployment(deployment_id="new", name="new", cluster_id=1, model_id=1, engine="vllm")
        db.add(dep)
        await db.flush()
        modern = InstanceSpec(gpu_arch="cann", assigned_node="n", ascend_phy_ids=[0])
        native = InstanceSpec(gpu_arch="cann", assigned_node="native")
        cuda = InstanceSpec(gpu_arch="nvidia", assigned_node="n")
        await ascend_inventory.mark_old_nodes(db, dep, [modern, native, cuda])
        assert not dep.legacy_ascend and not any(i.legacy_ascend for i in (modern, native, cuda))
        old = InstanceSpec(gpu_arch="cann", assigned_node="n")
        await ascend_inventory.mark_old_nodes(db, dep, [old])
        assert old.legacy_ascend and dep.legacy_ascend
