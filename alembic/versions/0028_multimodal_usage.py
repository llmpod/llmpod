"""多模态计量来源和上游用量，旧行保持 NULL。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0028_multimodal_usage"
down_revision = "0027_realtime_audio_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 日志表持续有写入，宁可让事务回滚重试，也不要排队阻塞后续请求。
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.add_column(
        "request_log",
        sa.Column("usage_source", sa.String(16), nullable=True, comment="多模态用量来源，missing 表示缺失时长免扣"),
    )
    op.add_column(
        "request_log",
        sa.Column("upstream_usage", JSONB(none_as_null=True), nullable=True, comment="多模态上游用量明细，仅用于对账"),
    )
    op.alter_column("request_log", "image_count", comment="文生图结算张数（按成品数，最多请求 n 张）")
    op.alter_column("request_log", "stt_seconds", comment="STT 转写/翻译音频秒数，取上游报告或媒体时长")


def downgrade() -> None:
    op.alter_column("request_log", "image_count", comment="文生图张数（请求侧 n，上游无 usage 按请求结算）")
    op.alter_column(
        "request_log",
        "stt_seconds",
        comment="STT 转写/翻译的音频时长（秒；上游 usage.seconds 或 verbose duration，纯文本格式为空）",
    )
    op.drop_column("request_log", "upstream_usage")
    op.drop_column("request_log", "usage_source")
