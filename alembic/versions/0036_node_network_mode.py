"""节点接入模式，存量和未指定模式的节点继续直连。"""

from alembic import op
import sqlalchemy as sa

revision = "0036_node_network_mode"
down_revision = "0035_model_download_size"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.add_column(
        "node",
        sa.Column(
            "network_mode",
            sa.String(12),
            nullable=False,
            server_default="direct",
            comment="推理接入模式 direct | tunnel",
        ),
    )
    op.create_check_constraint("ck_node_network_mode", "node", "network_mode IN ('direct','tunnel')")


def downgrade() -> None:
    op.drop_constraint("ck_node_network_mode", "node", type_="check")
    op.drop_column("node", "network_mode")
