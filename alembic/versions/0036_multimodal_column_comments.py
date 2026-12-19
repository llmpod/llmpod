"""补齐多模态改动遗留的列注释漂移。

Revision ID: 0036_multimodal_column_comments
Revises: 0035_model_download_size
Create Date: 2026-12-19

0024 与 0026 建立/改写的下述列注释之后，ORM comment 又随语义变更改过，
存量库不会自动获得 comment 变更，本 revision 按当前 ORM 现值显式 alter_column：

- ``model_endpoint.protocol`` / ``model_endpoint.operations``（候选不再按
  operations 过滤，语义改为「外部端点可选探测操作，本地部署为引擎支持的操作」）
- ``request_log.image_size_tier`` / ``request_log.image_size``
- ``voice_mapping.display_name``（补「注册时小写归一」）

纯注释变更，无结构影响；空库路径（create_all 一次成型）天然一致。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import String
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "0036_multimodal_column_comments"
down_revision: Union[str, None] = "0035_model_download_size"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 日志表持续有写入，宁可让事务回滚重试，也不要排队阻塞后续请求。
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.alter_column(
        "model_endpoint",
        "protocol",
        existing_type=String(50),
        comment="协议族：openai | anthropic（一族一条记录）",
    )
    op.alter_column(
        "model_endpoint",
        "operations",
        existing_type=JSONB(),
        comment="操作列表（外部端点可选探测操作，本地部署为引擎支持的操作）",
    )
    op.alter_column(
        "request_log",
        "image_size_tier",
        comment="图片计费档最长边上界（像素）。跨档、无上界、未命中或非图片操作时为空",
    )
    op.alter_column(
        "request_log",
        "image_size",
        comment="文生图请求原始 size 串（如 1024x768，畸形原样保留、超列宽截断；NULL=未传 size或非图片操作，与 image_count 联读区分）",
    )
    op.alter_column(
        "voice_mapping",
        "display_name",
        comment="展示名（调用方起的名字，注册时小写归一，同一 Key 内唯一）",
    )


def downgrade() -> None:
    op.alter_column(
        "voice_mapping",
        "display_name",
        comment="展示名（调用方起的名字，同一 Key 内唯一）",
    )
    op.alter_column(
        "request_log",
        "image_size",
        comment="文生图请求原始 size 串（如 1024x768，畸形原样保留；NULL=未传 size（计费按官方缺省 1024x1024 折档）或非图片操作，与 image_count 联读区分）",
    )
    op.alter_column(
        "request_log",
        "image_size_tier",
        comment="文生图计费档最长边上界（像素；NULL 与 image_count 联读：image_count 有值时 NULL=命中无上界末档，image_count 亦空=非图片操作）",
    )
    op.alter_column(
        "model_endpoint",
        "operations",
        existing_type=JSONB(),
        comment="承接的操作列表（openai.chat 等操作常量数组，运行时候选过滤判据；族段须等于 protocol）",
    )
    op.alter_column(
        "model_endpoint",
        "protocol",
        existing_type=String(50),
        comment="协议族：openai | anthropic（一族一条记录；承接哪些面见 operations）",
    )
