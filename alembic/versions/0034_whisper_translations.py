"""为已有的本地 vLLM 多语言 Whisper 端点补齐语音翻译操作。"""

from alembic import op

revision = "0034_whisper_translations"
down_revision = "0033_voice_endpoint_comment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    # 与 vLLM faces_for 一致，未指定镜像版本时沿用默认策略。保留端点 ID 和路由绑定。
    op.execute(
        r"""
        UPDATE model_endpoint e
        SET operations = e.operations || '["openai.audio_translations"]'::jsonb, updated_at = now()
        FROM model_deployment d JOIN model m ON m.id = d.model_id
        WHERE e.deployment_id = d.deployment_id AND e.protocol = 'openai'
          AND e.engine_type = 'vllm' AND d.engine = 'vllm' AND m.model_type = 'stt'
          AND lower(m.architecture) IN ('whisperforconditionalgeneration', 'whisper')
          AND coalesce(nullif(m.source_url, ''), m.name) !~* '(\.en|turbo|distil-whisper)\M'
          AND (d.spec->>'image_tag' IS NULL OR
              regexp_match(d.spec->>'image_tag', '^v?([0-9]+)\.([0-9]+)\.([0-9]+)')::numeric[]
                  >= ARRAY[0,9,2]::numeric[])
          AND e.operations ? 'openai.audio_transcriptions'
          AND NOT e.operations ? 'openai.audio_translations'
        """
    )


def downgrade() -> None:
    # 与 0031 相同，旧版网关已识别此操作，保留已有声明。
    pass
