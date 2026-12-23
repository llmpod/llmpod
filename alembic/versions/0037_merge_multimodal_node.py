"""合并多模态列注释与节点接入模式两条迁移。"""

revision = "0037_merge_multimodal_node"
down_revision = ("0036_multimodal_column_comments", "0036_node_network_mode")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
