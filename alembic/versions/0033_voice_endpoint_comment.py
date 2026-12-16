"""更新音色注册端点的列注释。"""

from alembic import op

revision = "0033_voice_endpoint_comment"
down_revision = "0032_vllm_omni_engine_split"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "voice_mapping",
        "endpoint_id",
        comment="音色注册端点（逻辑外键 → model_endpoint.id），合成和删除仅转发至该端点",
    )


def downgrade() -> None:
    op.alter_column(
        "voice_mapping",
        "endpoint_id",
        comment="注册落到的端点行（逻辑外键 → model_endpoint.id；删除转发按它解析，删了按部署兜底）",
    )
