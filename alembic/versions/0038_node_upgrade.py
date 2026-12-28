"""管理端按 Docker 节点和目标版本持久化升级重试限制。"""

from alembic import op
import sqlalchemy as sa

revision = "0038_node_upgrade"
down_revision = "0037_merge_multimodal_node"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "node_upgrade",
        sa.Column("node_id", sa.String(64), primary_key=True, comment="节点ID（→ node.id）"),
        sa.Column("target_version", sa.String(32), primary_key=True, comment="目标版本"),
        sa.Column("source_version", sa.String(32), nullable=False, comment="提议或收到回滚记录时的节点版本"),
        sa.Column("status", sa.String(16), nullable=False, comment="升级状态，只有 retryable 可自动重试"),
        sa.Column("attempt_id", sa.String(32), comment="管理端待核对的提议ID，不下发给节点"),
        sa.Column("proposed_at", sa.DateTime(timezone=True), comment="最近提议时间，只有回滚上报时为空"),
        sa.CheckConstraint("status IN ('pending','retryable','blocked','confirmed')", name="ck_node_upgrade_status"),
    )


def downgrade() -> None:
    op.drop_table("node_upgrade")
