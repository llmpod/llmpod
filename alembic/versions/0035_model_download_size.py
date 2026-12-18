"""为含多份权重的 Diffusers 仓库单独保留下载空间预算。"""

from alembic import op
import sqlalchemy as sa

revision = "0035_model_download_size"
down_revision = "0034_whisper_translations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.add_column("model", sa.Column("download_size_gb", sa.Float(), nullable=True, comment="下载文件总大小（GiB）"))


def downgrade() -> None:
    op.drop_column("model", "download_size_gb")
