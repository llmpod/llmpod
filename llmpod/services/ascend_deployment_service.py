"""管理端部署预检与调度共用的昇腾设备占用校验。"""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from llmpod.config.constants import GpuStatus
from llmpod.models.deployment_gpu_assignment import DeploymentGpuAssignment
from llmpod.models.gpu import Gpu
from llmpod.models.instance import Instance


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
