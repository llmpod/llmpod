"""按 master 的操作名补齐本地图像和音频端点，保留已有声明。"""

from alembic import op

revision = "0030_media_operations_backfill"
down_revision = "0029_retire_realtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    # 0032 才改引擎名，存量 vllm 图像与语音合成部署在此仍使用旧名字。
    op.execute(
        """
        UPDATE model_endpoint e
        SET operations = CASE m.model_type
                WHEN 'image' THEN '["openai.images_generations"]'::jsonb
                WHEN 'stt' THEN '["openai.audio_transcriptions"]'::jsonb
                WHEN 'tts' THEN '["openai.audio_speech"]'::jsonb
            END,
            updated_at = now()
        FROM model_deployment d JOIN model m ON m.id = d.model_id
        WHERE e.deployment_id = d.deployment_id AND e.protocol = 'openai'
          AND (e.operations IS NULL OR e.operations = '[]'::jsonb)
          AND (
              (m.model_type = 'image' AND e.path = 'images/generations'
               AND d.engine IN ('sglang', 'vllm', 'vllm-omni'))
           OR (m.model_type = 'stt' AND e.path = 'audio/transcriptions'
               AND d.engine IN ('sglang', 'vllm'))
           OR (m.model_type = 'tts' AND e.path = 'audio/speech'
               AND d.engine IN ('vllm', 'vllm-omni'))
          )
        """
    )


def downgrade() -> None:
    # 0029 已识别这些操作，无法区分人工声明和回填值，回退时保留。
    pass
