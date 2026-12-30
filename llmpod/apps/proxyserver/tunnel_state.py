"""网关根据节点和集群的运维状态决定维持、排空或关闭数据隧道。"""

import asyncio
from enum import Enum, auto

from llmpod.config.constants import NodeStatus
from llmpod.db import get_db_context
from llmpod.models.node import Node
from llmpod.services.cluster_access import validate_cluster


class TunnelState(Enum):
    ACTIVE = auto()
    DRAIN = auto()
    CLOSED = auto()


async def tunnel_state(node_id: str, cluster_id: int) -> TunnelState:
    """运维状态独立于控制连接：维护时排空，注销或集群停用时关闭。"""
    async with asyncio.timeout(4), get_db_context() as db:
        node = await db.get(Node, node_id)
        if not node or node.network_mode != "tunnel" or node.cluster_id != cluster_id:
            return TunnelState.CLOSED
        if not await validate_cluster(cluster_id, db):
            return TunnelState.CLOSED
        if node.status in (NodeStatus.MAINTENANCE, NodeStatus.DRAINED):
            return TunnelState.DRAIN
        return TunnelState.ACTIVE
