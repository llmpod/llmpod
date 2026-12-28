"""Docker 节点最近一次目标版本升级，兼容没有本地回滚记录的旧升级器。"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from llmpod.db.base import Base


class NodeUpgrade(Base):
    __tablename__ = "node_upgrade"

    node_id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="节点ID（→ node.id）")
    target_version: Mapped[str] = mapped_column(String(32), primary_key=True, comment="目标版本")
    source_version: Mapped[str] = mapped_column(String(32), comment="提议或收到回滚记录时的节点版本")
    status: Mapped[str] = mapped_column(String(16), comment="升级状态，只有 retryable 可自动重试")
    attempt_id: Mapped[str | None] = mapped_column(String(32), comment="管理端待核对的提议ID，不下发给节点")
    proposed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), comment="最近提议时间，只有回滚上报时为空"
    )

    __table_args__ = (
        CheckConstraint("status IN ('pending','retryable','blocked','confirmed')", name="ck_node_upgrade_status"),
    )
