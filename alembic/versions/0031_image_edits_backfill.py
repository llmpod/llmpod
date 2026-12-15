"""按引擎及图像模型架构补齐本地编辑能力。"""

from alembic import op

revision = "0031_image_edits_backfill"
down_revision = "0030_media_operations_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '2s'")
    # 两个引擎的编辑能力快照各自独立。未知架构只保留生成能力。
    op.execute(
        """
        UPDATE model_endpoint e
        SET operations = e.operations || '["openai.images_edits"]'::jsonb, updated_at = now()
        FROM model_deployment d JOIN model m ON m.id = d.model_id
        WHERE e.deployment_id = d.deployment_id AND e.protocol = 'openai'
          AND m.model_type = 'image' AND e.path = 'images/generations'
          AND e.operations = '["openai.images_generations"]'::jsonb
          AND (
              (d.engine = 'sglang' AND lower(m.architecture) IN (
                  'qwenimage21pipeline', 'flux2pipeline', 'flux2kleinpipeline',
                  'flux2kleinbasepipeline', 'flux3imagepipeline', 'hunyuanimage3pipeline'
              ))
           OR (d.engine IN ('vllm', 'vllm-omni') AND lower(m.architecture) IN (
                  'flux2kleinpipeline', 'flux2kleinbasepipeline', 'flux3imagepipeline'
              ))
          )
        """
    )


def downgrade() -> None:
    # 同 0030，保留旧版网关已识别的操作，避免删掉人工声明。
    pass
