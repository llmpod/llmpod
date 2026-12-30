"""从部署拓扑批量定位本地端点的服务实例。"""

from collections.abc import Iterable
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment.constants import SERVING_ENGINE_ROLES
from llmpod.apps.manager.deployment.models import Instance, ModelDeploymentInstance as Engine
from llmpod.models.model_endpoint import ModelEndpoint
from llmpod.models.node import Node


class ServingHead(NamedTuple):
    node_id: str
    instance_id: str
    mode: str


async def resolve_serving_heads(
    db: AsyncSession, endpoints: Iterable[ModelEndpoint]
) -> list[tuple[ModelEndpoint, ServingHead]]:
    """仅返回归属明确且主分片唯一的本地端点，避免将请求送往其他部署。"""
    local = [e for e in endpoints if e.deployment_id is not None]
    replicas = {e.model_deployment_replica_id for e in local if e.model_deployment_replica_id}
    heads: dict[tuple[str, str], ServingHead | None] = {}
    if replicas:
        rows = await db.execute(
            select(Engine.replica_id, Instance.deployment_id, Instance.instance_id, Node.id, Node.network_mode)
            .join_from(Engine, Instance, Instance.model_deployment_instance_id == Engine.instance_id)
            .join(Node, Node.id == Instance.assigned_node)
            .where(
                Engine.replica_id.in_(replicas),
                Engine.role.in_(SERVING_ENGINE_ROLES),
                Instance.spec["node_rank"].as_integer() == 0,
            )
        )
        for replica, deployment, instance, node, mode in rows:
            key = (replica, deployment)
            heads[key] = None if key in heads else ServingHead(node, instance, mode)

    # 四层拓扑引入前，端点直接记录 rank-0 实例。仅保留可确认归属的旧直连地址。
    legacy = {}
    legacy_ids = {e.instance_id for e in local if not e.model_deployment_replica_id and e.instance_id}
    if legacy_ids:
        rows = await db.execute(
            select(Instance.instance_id, Instance.deployment_id, Instance.assigned_node)
            .join(Node, Node.id == Instance.assigned_node)
            .where(
                Instance.instance_id.in_(legacy_ids),
                Instance.model_deployment_instance_id.is_(None),
                Instance.rank == 0,
                Node.network_mode == "direct",
            )
        )
        for instance, deployment, node in rows:
            legacy[instance, deployment] = ServingHead(node, instance, "direct")

    result = []
    for endpoint in local:
        replica_id = endpoint.model_deployment_replica_id
        if replica_id:
            head = heads.get((replica_id, endpoint.deployment_id))
        else:
            head = legacy.get((endpoint.instance_id, endpoint.deployment_id))
        if head is not None:
            result.append((endpoint, head))
    return result
