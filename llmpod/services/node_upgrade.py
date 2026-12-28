"""Docker 升级保护。旧节点没有尝试 ID，丢失回执时无法排除已经替换并回滚。"""

from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.models.node import Node
from llmpod.models.node_upgrade import NodeUpgrade
from llmpod.utils import now_utc

REPROPOSE_COOLDOWN = 600.0


async def reserve_upgrade(db: AsyncSession, node_id: str, source: str, target: str, *, auto: bool) -> str | None:
    """按节点串行化首次插入及重试。调用方必须先提交，再往控制通道发送。"""
    node = await db.get(Node, node_id, with_for_update=True)
    if node is None or node.version != source:
        return None

    record = await db.get(NodeUpgrade, (node_id, target), with_for_update=True)
    now = now_utc()
    if record is None:
        record = NodeUpgrade(node_id=node_id, target_version=target, status="pending")
        db.add(record)
    elif record.status != "retryable":
        if auto:
            return None
        # 管理员重试覆盖了未决提议，旧回执可能迟到。后续即使报拉取失败也不能解除限制。
        record.status = "blocked"
    else:
        if auto and record.proposed_at and (now - record.proposed_at).total_seconds() < REPROPOSE_COOLDOWN:
            return None
        record.status = "pending"

    record.source_version = source
    record.proposed_at = now
    record.attempt_id = uuid4().hex
    return record.attempt_id


async def record_upgrade_result(
    db: AsyncSession, node_id: str, target: str, attempt_id: str, result: str, error_class: str
) -> None:
    """仅明确在替换前失败才可重试。成功通知仍须由目标版本的注册和心跳核实。"""
    record = await db.get(NodeUpgrade, (node_id, target), with_for_update=True)
    if record is None or record.attempt_id != attempt_id:
        return
    record.attempt_id = None
    if record.status != "pending" or result == "success":
        return
    before_replace = result == "pull_failed" or (
        result == "unknown_error" and error_class in {"docker_unavailable", "suspend_failed", "snapshot_failed"}
    )
    record.status = "retryable" if before_replace else "blocked"


async def record_rollback(db: AsyncSession, node_id: str, source: str, target: str) -> None:
    """节点主动报告回滚时，即使本机从未提议也要记住。"""
    await db.execute(
        insert(NodeUpgrade)
        .values(node_id=node_id, source_version=source, target_version=target, status="blocked")
        .on_conflict_do_update(
            index_elements=["node_id", "target_version"], set_={"status": "blocked", "attempt_id": None}
        )
    )


async def confirm_upgrade(db: AsyncSession, node_id: str, version: str) -> None:
    """新容器完成注册且仍可心跳。保留记录，日后再次退回旧版也不自动重发。"""
    await db.execute(
        update(NodeUpgrade)
        .where(NodeUpgrade.node_id == node_id, NodeUpgrade.target_version == version, NodeUpgrade.status != "confirmed")
        .values(status="confirmed", attempt_id=None)
    )
