"""节点模型副本的导入、查询与解绑。副本和模型记录由调用方在同一事务中提交。"""

from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment.constants import (
    DEPLOYMENT_TERMINAL_STATUSES,
    NodeModelDesiredState,
    NodeModelState,
)
from llmpod.apps.manager.model_source.inference import first_gguf_shard
from llmpod.config.enums import ModelSource
from llmpod.core.exceptions import Conflict, LLMPodError, LLMPodValidationError, NotFound
from llmpod.apps.manager.deployment.models import Instance, ModelDeployment, NodeModel
from llmpod.models.model import Model


async def list_copies(db: AsyncSession, model_id: int) -> list[NodeModel]:
    return list((await db.execute(select(NodeModel).where(NodeModel.model_id == model_id))).scalars())


async def count_present(db: AsyncSession, model_ids: list[int]) -> Counter[int]:
    """仅统计节点已确认存在的副本。"""
    if not model_ids:
        return Counter()
    rows = (await db.execute(select(NodeModel).where(NodeModel.model_id.in_(model_ids)))).scalars()
    return Counter(row.model_id for row in rows if row.status == NodeModelState.PRESENT)


async def record_import(
    db: AsyncSession,
    model_id: int,
    node_id: str,
    node_dir: str,
    *,
    total_bytes: int | None,
    source_kind: str | None,
    weight_files: list[str],
    new_model: bool = False,
) -> None:
    """记录已探测的节点目录。同一节点重新导入时刷新原记录，保留已有校验信息。"""
    copies = [] if new_model else await list_copies(db, model_id)
    copy = next((row for row in copies if row.node_id == node_id), None)
    if copy is None:
        copy = NodeModel(model_id=model_id, node_id=node_id)
        db.add(copy)
    # GGUF 指向首个分片，其余格式使用目录。
    rel = first_gguf_shard(weight_files) if source_kind in ("single_gguf", "gguf_shards") else None
    copy.desired_state = NodeModelDesiredState.PRESENT
    copy.status = NodeModelState.PRESENT
    copy.local_dir = node_dir
    copy.model_path = f"{node_dir.rstrip('/')}/{rel}" if rel else node_dir
    copy.bytes_total = total_bytes
    copy.bytes_done = total_bytes or 0
    copy.last_error = None
    copy.last_checked_at = datetime.now(timezone.utc)


async def remove_copy(db: AsyncSession, m: Model, node_id: str, *, delete_files: bool) -> bool:
    """检查部署占用和目录共享，按需先删除文件，成功后再解除绑定。"""
    model_id = m.id
    rows = await list_copies(db, model_id)
    nm = next((r for r in rows if r.node_id == node_id), None)
    if nm is None:
        raise NotFound("NodeModel", f"{model_id}/{node_id}")

    deployments = list(
        (await db.execute(select(ModelDeployment).where(ModelDeployment.model_id == model_id))).scalars()
    )
    if deployments:
        deployment_ids = {d.deployment_id for d in deployments}
        instances = list(
            (await db.execute(select(Instance).where(Instance.deployment_id.in_(deployment_ids)))).scalars()
        )
        on_node = any(inst.assigned_node == node_id for inst in instances)
        # 节点目录模型不会自动下载：只要还有活跃部署，任何副本都可能是它的唯一供给，
        # 一律不删。其它来源规划期尚无 instance，删掉副本最多触发一次重下，不拦。
        active_node_model = ModelSource.is_node_source(m.source) and any(
            dep.status not in DEPLOYMENT_TERMINAL_STATUSES for dep in deployments
        )
        if on_node or active_node_model:
            raise Conflict("该模型在此节点上仍有部署（含规划中），请先删除相关部署")

    files_removed = False
    if delete_files:
        if not nm.local_dir:
            raise LLMPodValidationError("记录中没有模型目录，无法删除文件")
        if not ModelSource.is_node_source(m.source):
            # 非节点目录来源的副本目录可能被其它模型行共享（canonical 目录），直接删会把
            # 别的记录正在使用的权重端掉——与删模型的 sibling 检查同口径
            from llmpod.apps.manager.deployment.placement import canonical_local_dir

            canonical = canonical_local_dir(m)
            # 单 where 查询 + Python 过滤（FakeSession 只支持单条件 where）
            siblings = (
                list((await db.execute(select(Model).where(Model.source == m.source))).scalars())
                if m.source is not None
                else []
            )
            siblings = [sib for sib in siblings if sib.id != m.id]
            if any(canonical_local_dir(sib) == canonical for sib in siblings):
                raise Conflict("该模型目录与其他记录共享，不能直接删除文件；请选择仅移除记录")
        from llmpod.apps.manager import dispatch

        result = await dispatch.remove_model_dir(node_id, nm.local_dir)
        if not result.removed:
            raise LLMPodError(result.message or "节点删除模型目录失败")
        files_removed = True

    await db.delete(nm)
    return files_removed


async def remove_for_model_deletion(db: AsyncSession, model_id: int) -> None:
    """删除模型时先检查所有部署引用，再清理副本记录。"""
    # 有部署引用时拒绝删除——否则删掉配方后部署的 load_deployment 会 NotFound，无法再启动。
    # 用 select 行（非 func.count）：FakeSession 仅支持 select.where 等值过滤，count 会恒 0。
    deps = list((await db.execute(select(ModelDeployment).where(ModelDeployment.model_id == model_id))).scalars())
    if deps:
        raise Conflict(f"模型被 {len(deps)} 个部署引用，请先删除相关部署再删模型")

    # node_model 副本行一并清（否则模型删了副本行成孤儿，nodes_with_model 还会数到它）
    await db.execute(delete(NodeModel).where(NodeModel.model_id == model_id))
