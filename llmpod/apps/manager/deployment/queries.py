"""部署与实例的只读查询，供管理端统计使用。"""

from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment.constants import DeploymentStatus
from llmpod.apps.manager.deployment.models import Instance, ModelDeployment, ModelDeploymentReplica
from llmpod.models.node import Node


async def deployed_model_ids(db: AsyncSession) -> set[int]:
    """有部署的 model_id 集合。"""
    rows = (await db.execute(select(ModelDeployment.model_id))).scalars()
    return {int(model_id) for model_id in rows}


async def count_by_engine(db: AsyncSession) -> dict[str, int]:
    """按引擎统计全部部署，包括已停止的部署。"""
    rows = (await db.execute(select(ModelDeployment.engine))).scalars()
    return dict(Counter(rows))


async def count_deployment_features(db: AsyncSession) -> tuple[int, int]:
    """返回多副本部署数、含 CPU 实例的部署数，每项按部署去重。"""
    replica_rows = (await db.execute(select(ModelDeploymentReplica.deployment_id))).scalars()
    multi_replica_count = sum(n >= 2 for n in Counter(replica_rows).values())

    # CPU 形态部署数：纯 CPU 部署不落 GPU 分配行（DeploymentGpuAssignment 只写
    # nvidia/cann），形态标记在 Instance.spec 的 gpu_arch=="cpu"（同一部署多实例只计一次）
    instance_rows = (await db.execute(select(Instance.deployment_id, Instance.spec))).all()
    cpu_deployments = set()
    for deployment_id, spec in instance_rows:
        if deployment_id is not None and isinstance(spec, dict) and spec.get("gpu_arch") == "cpu":
            cpu_deployments.add(deployment_id)
    return multi_replica_count, len(cpu_deployments)


_LIVE_INSTANCE_STATUSES = ("RUNNING", "READY", "STARTING", "CRASHED", "FAILED")


async def load_live_instances(db: AsyncSession, *, deployment_id: str | None = None) -> list[tuple]:
    """活跃实例清单（Instance 表 = 权威来源）：(instance_id, deployment_id, rank, status, endpoint, 部署名, engine)。

    engine_grid 与 engine_history 共用同一口径——两处各写一份 join 时，改状态
    词表只会改到一边，网格与热力图的实例名单就分叉了。endpoint 为 NULL 即
    headless worker（无 API 端点，也就没有 /metrics），网格据此标注「不暴露
    指标属预期」。
    """
    conds = [Instance.status.in_(_LIVE_INSTANCE_STATUSES)]
    if deployment_id is not None:
        conds.append(Instance.deployment_id == deployment_id)
    return list(
        (
            await db.execute(
                select(
                    Instance.instance_id,
                    Instance.deployment_id,
                    Instance.rank,
                    Instance.status,
                    Instance.endpoint,
                    ModelDeployment.name,
                    ModelDeployment.engine,
                )
                .join(ModelDeployment, ModelDeployment.deployment_id == Instance.deployment_id)
                .where(*conds)
            )
        ).all()
    )


async def online_model_counts(db: AsyncSession) -> tuple[int, dict[str, int]]:
    """返回运行中的模型数量和各引擎的活跃实例数。"""
    online_models = (
        await db.execute(
            select(func.count(func.distinct(ModelDeployment.model_id))).where(
                ModelDeployment.status == DeploymentStatus.RUNNING
            )
        )
    ).scalar()
    engine_instance_count = {
        engine: int(n or 0)
        for engine, n in (
            await db.execute(
                select(ModelDeployment.engine, func.count(Instance.instance_id))
                .join(Instance, Instance.deployment_id == ModelDeployment.deployment_id)
                .where(Instance.status.in_(("RUNNING", "READY", "STARTING")))
                .group_by(ModelDeployment.engine)
            )
        ).all()
    }
    return int(online_models or 0), engine_instance_count


async def count_by_status(db: AsyncSession) -> dict[str, int]:
    stmt = select(ModelDeployment.status, func.count(ModelDeployment.deployment_id)).group_by(ModelDeployment.status)
    return {status: count for status, count in (await db.execute(stmt)).all()}


async def recent_deployments(db: AsyncSession, limit: int):
    stmt = (
        select(ModelDeployment.deployment_id, ModelDeployment.name, ModelDeployment.status)
        .order_by(ModelDeployment.updated_at.desc())
        .limit(limit)
    )
    return (await db.execute(stmt)).all()


async def deployment_names(db: AsyncSession, deployment_ids: set[str]) -> dict[str, str]:
    if not deployment_ids:
        return {}
    stmt = select(ModelDeployment.deployment_id, ModelDeployment.name).where(
        ModelDeployment.deployment_id.in_(deployment_ids)
    )
    return {deployment_id: name for deployment_id, name in (await db.execute(stmt)).all()}


async def load_metric_instances(db: AsyncSession):
    """抓取引擎指标的候选实例，仅含运行或就绪的分片。"""
    return list(
        (
            await db.execute(
                select(Instance, Node.ip, ModelDeployment.engine, Node.network_mode)
                .join(Node, Node.id == Instance.assigned_node)
                .join(ModelDeployment, ModelDeployment.deployment_id == Instance.deployment_id)
                .where(Instance.status.in_(("RUNNING", "READY")))
            )
        ).all()
    )
