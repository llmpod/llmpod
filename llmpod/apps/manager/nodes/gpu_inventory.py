"""节点 GPU 资产查询。静态资产和在线状态来自 Manager 同步的节点上报。"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.config.constants import GpuStatus
from llmpod.core.exceptions import NotFound
from llmpod.models.cluster import Cluster
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.models.node import Node


async def list_gpus(
    db: AsyncSession, *, node_id: str | None, status: str | None, page: int, page_size: int
) -> tuple[list[Gpu], int]:
    filters = []
    if node_id:
        filters.append(Gpu.node_id == node_id)
    if status:
        filters.append(Gpu.status == status)
    count = select(func.count(Gpu.id)).where(*filters)
    total = (await db.execute(count)).scalar() or 0
    stmt = select(Gpu).where(*filters).order_by(Gpu.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return list((await db.execute(stmt)).scalars()), total


async def get_gpu(db: AsyncSession, gpu_id: int) -> Gpu:
    stmt = select(Gpu).where(Gpu.id == gpu_id)
    gpu = (await db.execute(stmt)).scalar_one_or_none()
    if not gpu:
        raise NotFound("Gpu", gpu_id)
    return gpu


async def gpus_for_nodes(db: AsyncSession, node_ids: list[str], *, online_only: bool) -> list[Gpu]:
    """调度预检只选在线卡，展示设备清单时保留离线和过期卡。"""
    stmt = select(Gpu).where(Gpu.node_id.in_(node_ids))
    if online_only:
        stmt = stmt.where(Gpu.status == GpuStatus.ONLINE)
    return list((await db.execute(stmt)).scalars())


async def get_gpu_host_map(db: AsyncSession, gpu_ids: list[int]) -> dict[int, dict]:
    """批量取 ``gpu_id → {node_hostname, cluster_id, cluster_name}``。

    一条 join：gpu → node → cluster。未出现的 gpu_id 由调用方补空。
    """
    if not gpu_ids:
        return {}
    stmt = (
        select(Gpu.id, Node.hostname, Node.cluster_id, Cluster.name)
        .join(Node, Node.id == Gpu.node_id)
        .outerjoin(Cluster, Cluster.id == Node.cluster_id)
        .where(Gpu.id.in_(gpu_ids))
    )
    mapping: dict[int, dict] = {}
    for gid, hostname, cluster_id, cluster_name in (await db.execute(stmt)).all():
        mapping[gid] = {
            "node_hostname": hostname,
            "cluster_id": cluster_id,
            "cluster_name": cluster_name,
        }
    return mapping


async def count_gpus_by_cluster(db: AsyncSession, cluster_ids: list[int]) -> dict[int, int]:
    gpu_stmt = (
        select(Node.cluster_id, func.count(Gpu.id))
        .join(Gpu, Gpu.node_id == Node.id)
        .where(Node.cluster_id.in_(cluster_ids))
        .group_by(Node.cluster_id)
    )
    return {cid: cnt for cid, cnt in (await db.execute(gpu_stmt)).all()}


async def count_gpus_by_node(db: AsyncSession):
    """按节点返回 GPU 总数和在线数。"""
    return (
        await db.execute(
            select(
                Gpu.node_id,
                func.count(Gpu.id),
                func.count(Gpu.id).filter(Gpu.status == GpuStatus.ONLINE),
            ).group_by(Gpu.node_id)
        )
    ).all()


async def gpu_capacity(db: AsyncSession) -> tuple[dict[str, int], float]:
    """返回各型号数量和总显存，不区分在线状态。"""
    # GPU 行数是单机规模（几十~几百），平铺拉回 Python 侧分组 + 累加
    gpu_rows = (await db.execute(select(Gpu.name, Gpu.total_vram_gb))).all()
    gpu_by_model: dict[str, int] = {}
    vram_total_gb = 0.0
    for name, vram in gpu_rows:
        gpu_by_model[name] = gpu_by_model.get(name, 0) + 1
        vram_total_gb += float(vram or 0)
    return gpu_by_model, vram_total_gb
