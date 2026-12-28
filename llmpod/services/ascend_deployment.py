"""旧版 Docker 昇腾部署的运行配置留在实例上，占用按当前节点真实设备记录。"""

from __future__ import annotations

import logging
from collections import defaultdict

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from llmpod.apps.manager.deployment.ascend_compat import resolve_legacy_devices
from llmpod.apps.manager.deployment.resource_ledger import ReservationMove
from llmpod.apps.manager.deployment.scheduler.gpu import card_reserve
from llmpod.apps.manager.deployment.schemas import GpuCandidate, InstanceSpec
from llmpod.config.constants import GpuStatus
from llmpod.core.exceptions import Conflict
from llmpod.models.deployment_gpu_assignment import DeploymentGpuAssignment
from llmpod.models.gpu import Gpu
from llmpod.models.instance import Instance
from llmpod.models.model_deployment import ModelDeployment
from llmpod.models.node import Node
from llmpod.tunnel.schemas.system import GpuInfo

log = logging.getLogger(__name__)


async def _docker_nodes(db: AsyncSession, node_ids: set[str]) -> set[str]:
    if not node_ids:
        return set()
    nodes = (await db.execute(select(Node).where(Node.id.in_(node_ids)))).scalars()
    return {node.id for node in nodes if "udocker" not in (node.capabilities or [])}


async def docker_pool(db: AsyncSession, pool: list[GpuCandidate]) -> list[GpuCandidate]:
    docker = await _docker_nodes(db, {g.node_id for g in pool if g.arch == "cann"})
    return [g for g in pool if g.arch != "cann" or g.node_id in docker]


async def mark_old_nodes(db: AsyncSession, dep: ModelDeployment, instances: list[InstanceSpec]) -> None:
    """管理端先升级时，尚未上报物理号的 Docker 节点仍按板分配。"""
    candidates = [i for i in instances if i.gpu_arch == "cann" and i.assigned_node and i.ascend_phy_ids is None]
    docker = await _docker_nodes(db, {i.assigned_node for i in candidates})
    for inst in candidates:
        if inst.assigned_node in docker:
            inst.legacy_ascend = True
            dep.legacy_ascend = True


async def _previous_boards(db: AsyncSession, node_id: str) -> dict[int, str]:
    rows = (await db.execute(select(Gpu).where(Gpu.node_id == node_id, Gpu.arch == "cann"))).scalars().all()
    # 正常升级也会先断开控制连接，此时 mark_node_offline 已将整份清单标为离线。
    # 若还有当前清单，绝不混入历史离线卡。跨板绑定还必须通过完整板卡集合核对。
    current = [row for row in rows if row.status != GpuStatus.OFFLINE]
    boards = {}
    for row in current or rows:
        if (row.spec or {}).get("ascend_phy_id") is not None:
            continue
        if row.index in boards:
            return {}
        boards[row.index] = row.uuid
    return boards


async def reconcile_inventory(db: AsyncSession, node_id: str, reported: list[GpuInfo]) -> list[ReservationMove]:
    """先核对上次板卡清单，再和本次 GPU 同步一起提交。停止的实例只记绑定，不占显存。"""
    pool = [
        GpuCandidate(
            node_id=node_id,
            uuid=g.uuid,
            index=g.index,
            ascend_phy_id=g.ascend_phy_id,
            arch=g.arch,
            status=GpuStatus.ONLINE,
            total_vram_gb=g.total_vram_gb,
            name=g.name,
        )
        for g in reported
        if g.arch == "cann" and g.uuid
    ]
    if not pool:
        return []
    stmt = select(Instance).where(
        Instance.assigned_node == node_id, Instance.spec["legacy_ascend"].as_boolean().is_(True)
    )
    rows = list((await db.execute(stmt.with_for_update())).scalars())
    if not rows:
        return []
    previous = await _previous_boards(db, node_id)
    by_uuid = {g.uuid: g for g in pool}
    assignments = defaultdict(list)
    stmt = select(DeploymentGpuAssignment).where(DeploymentGpuAssignment.instance_id.in_([i.instance_id for i in rows]))
    for assignment in (await db.execute(stmt.with_for_update())).scalars():
        assignments[assignment.instance_id].append(assignment)

    moves = []
    for row in rows:
        if not (row.spec or {}).get("legacy_ascend"):
            continue
        try:
            inst = InstanceSpec.model_validate(row.spec)
            if (inst.assigned_node and inst.assigned_node != node_id) or (
                inst.instance_id and inst.instance_id != row.instance_id
            ):
                raise Conflict("实例规格与原节点或实例记录不符")
            inst.assigned_node = node_id
            actual = resolve_legacy_devices(inst, pool, previous_boards=previous)
        except (Conflict, ValidationError) as error:
            # 不动容器。调度侧会排除尚有占用但不能确认的设备。
            log.warning("旧昇腾实例 %s 无法核对原挂载，保留原配置：%s", row.instance_id, error)
            continue
        if by_uuid[actual[0]].ascend_phy_id is not None and inst.ascend_chip_uuids is None:
            row.spec = {**row.spec, "ascend_chip_uuids": actual}
        # 向前升级和节点回滚两个方向都按原挂载顺序对齐，不能按数据库行顺序对应。
        mapping = dict(zip(inst.assigned_gpu_uuids, actual, strict=True))
        if inst.ascend_chip_uuids:
            mapping.update(zip(inst.ascend_chip_uuids, actual, strict=True))
        for assignment in assignments[row.instance_id]:
            old = assignment.gpu_uuid
            new = mapping.get(old)
            if not new or old == new or assignment.deployment_id != row.deployment_id:
                continue
            gb = card_reserve(by_uuid[new], assignment.gpu_memory_utilization)
            moves.append(ReservationMove(row.deployment_id, old, new, gb))
            assignment.gpu_uuid = new
            assignment.allocated_vram_gb = gb
    return moves


async def unverified_devices(db: AsyncSession, gpus: list[Gpu]) -> set[str]:
    """仍在使用但绑定无法证实的旧设备不参与新调度。停止释放 assignment 后自动解除。"""
    by_node = defaultdict(list)
    for gpu in gpus:
        if gpu.arch == "cann" and gpu.status == GpuStatus.ONLINE:
            by_node[gpu.node_id].append(gpu)
    if not by_node:
        return set()
    stmt = (
        select(Instance)
        .options(load_only(Instance.instance_id, Instance.assigned_node, Instance.spec))
        .where(Instance.assigned_node.in_(list(by_node)))
    )
    uncertain = defaultdict(set)
    for row in (await db.execute(stmt)).scalars():
        spec = row.spec or {}
        legacy = spec.get("legacy_ascend")
        ids = (spec.get("assigned_gpus") if legacy else spec.get("ascend_phy_ids")) or []
        if not legacy and not ids:
            continue
        boards = spec.get("assigned_gpu_uuids") or []
        chips = (spec.get("ascend_chip_uuids") or []) if legacy else boards
        for gpu in by_node[row.assigned_node]:
            physical = (gpu.spec or {}).get("ascend_phy_id")
            # 回滚到按板上报的节点后，旧容器仍按 /dev/davinciN 占用。
            # 序号变化或只有芯片记录时，不能将相同设备再分给另一个部署。
            number = gpu.index if physical is None else physical
            expected = boards if physical is None else chips
            if spec.get("legacy_ascend_conflict") or not isinstance(ids, list) or not ids:
                uncertain[row.instance_id].add(gpu.uuid)
            elif number in ids and (
                not isinstance(expected, list) or len(ids) != len(expected) or expected[ids.index(number)] != gpu.uuid
            ):
                uncertain[row.instance_id].add(gpu.uuid)
    blocked = set()
    if uncertain:
        stmt = select(DeploymentGpuAssignment).where(DeploymentGpuAssignment.instance_id.in_(list(uncertain)))
        for assignment in (await db.execute(stmt)).scalars():
            blocked.update(uncertain[assignment.instance_id])
    return blocked
