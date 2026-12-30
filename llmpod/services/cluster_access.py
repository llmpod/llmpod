"""引导接口、控制连接和数据隧道统一校验集群的接入状态。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.config.constants import ClusterStatus
from llmpod.models.cluster import Cluster


async def validate_cluster(cluster_id: int, db: AsyncSession) -> bool:
    """检查集群是否存在且处于活跃状态。"""
    stmt = select(Cluster).where(Cluster.id == cluster_id, Cluster.status == ClusterStatus.ACTIVE)
    result = await db.execute(stmt)
    return result.scalar_one_or_none() is not None
