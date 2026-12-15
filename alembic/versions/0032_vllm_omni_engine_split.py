"""将图像、语音合成部署及对应端点迁移至独立的 vllm-omni 引擎。"""

from alembic import op
from sqlalchemy import text

revision = "0032_vllm_omni_engine_split"
down_revision = "0031_image_edits_backfill"
branch_labels = None
depends_on = None


def _rename_engine(old: str, new: str) -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.execute(
        text(
            """
            WITH changed AS (
                UPDATE model_deployment d
                SET engine = :new, updated_at = now()
                FROM model m
                WHERE d.model_id = m.id AND d.engine = :old AND m.model_type IN ('image', 'tts')
                RETURNING d.deployment_id
            )
            UPDATE model_endpoint e
            SET engine_type = :new, updated_at = now()
            FROM changed
            WHERE e.deployment_id = changed.deployment_id AND e.engine_type = :old
            """
        ).bindparams(old=old, new=new)
    )


def upgrade() -> None:
    _rename_engine("vllm", "vllm-omni")


def downgrade() -> None:
    _rename_engine("vllm-omni", "vllm")
