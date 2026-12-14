"""下线双向会话和实时转写，保留存量库中的原始计量与价格供历史对账。"""

from alembic import op

revision = "0029_retire_realtime"
down_revision = "0028_multimodal_usage"
branch_labels = None
depends_on = None

_RETIRED = "ARRAY['openai.realtime', 'openai.realtime_transcription']::text[]"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    # 模型列表按发布状态展示。先检查全部绑定，保留有其他已启用能力的路由，
    # 上游的临时健康状态不影响是否下架。
    op.execute(
        f"""
        UPDATE route SET status = 'unpublished', updated_at = now()
        WHERE status = 'published' AND id IN (
            SELECT b.route_id
            FROM route_binding b JOIN model_endpoint e ON e.id = b.endpoint_id
            GROUP BY b.route_id
            HAVING bool_or(e.operations ?| {_RETIRED})
               AND NOT bool_or(b.enabled AND e.enabled AND e.operations - {_RETIRED} <> '[]'::jsonb)
        )
        """
    )
    # 逐项移除，保留其他操作的原顺序、绑定和手动禁用状态。
    op.execute(
        f"""
        UPDATE model_endpoint
        SET operations = operations - {_RETIRED},
            enabled = enabled AND operations - {_RETIRED} <> '[]'::jsonb,
            updated_at = now()
        WHERE operations ?| {_RETIRED}
        """
    )


def downgrade() -> None:
    # 新装库由 create_all 直接建最新结构，回退时补齐 0027 的列。
    # 已移除的端点声明无法推断，回退后须由管理员重新声明、启用和发布。
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.execute(
        """
        ALTER TABLE route
        ADD COLUMN IF NOT EXISTS audio_input_price_per_second numeric(12, 6),
        ADD COLUMN IF NOT EXISTS audio_output_price_per_second numeric(12, 6)
        """
    )
    op.execute(
        """
        ALTER TABLE request_log
        ADD COLUMN IF NOT EXISTS audio_input_seconds numeric(10, 3),
        ADD COLUMN IF NOT EXISTS audio_output_seconds numeric(10, 3)
        """
    )
