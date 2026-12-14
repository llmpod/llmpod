"""Route/RequestLog 多模态列 + VoiceMapping 表（Omni 网关首批）。

Revision ID: 0026_multimodal_pricing_columns
Revises: 0024_operation_family_two
Create Date: 2026-12-09

Omni 网关首批多模态面（transcriptions / translations / speech / images
generations / edits / voices）的计费、计量与归属落库：

- ``route.stt_price_per_second``：STT 按秒定价（元/秒）。TTS 不新增列——token
  口径复用既有 per_mtok 两列（输入=待合成文本 token，输出=生成音频 token）。
- ``route.image_tiers``：文生图按张 × 尺寸区间档定价表（JSONB 数组，元素
  ``{until_edge: 最长边上界像素, price: 元/张}``，末档 until_edge 省略=无上界末档）。
- ``request_log.stt_seconds``：STT 时长（上游 usage.seconds / verbose duration）。
- ``request_log.image_count`` / ``image_size_tier`` / ``image_size``：文生图
  张数（请求侧 n，上游无 usage 按请求结算）、计费命中档的最长边上界（计费
  口径回写对账）与请求原始 size 串（区分「没传尺寸」与「显式传尺寸」）。
- ``voice_mapping`` 新表：TTS 音色归属映射（平台 id / 展示名 / 引擎唯一名 /
  归属 Key / 部署 / 端点），全逻辑外键（仓内约定）；租户归属不冗余（查询
  全按 Key，租户维度从 Key 取）。

新列全部可空、默认 NULL（= 不计费 / 非多模态操作），存量行为不变。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import Column, DateTime, Index, Integer, Numeric, String, func
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "0026_multimodal_pricing_columns"
down_revision: Union[str, None] = "0024_operation_family_two"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "route",
        Column(
            "stt_price_per_second",
            Numeric(12, 6),
            nullable=True,
            comment="STT 按秒定价（元/秒；transcriptions/translations 用，空=不计费）",
        ),
    )
    op.add_column(
        "route",
        Column(
            "image_tiers",
            JSONB(),
            nullable=True,
            comment="文生图按张×尺寸区间档定价表（JSONB 数组，元素 {until_edge: 最长边上界像素, price: 元/张}，末档 until_edge 省略=无上界末档；空=不计费）",
        ),
    )
    op.add_column(
        "request_log",
        Column(
            "stt_seconds",
            Numeric(10, 3),
            nullable=True,
            comment="STT 转写/翻译的音频时长（秒；上游 usage.seconds 或 verbose duration，纯文本格式为空）",
        ),
    )
    op.add_column(
        "request_log",
        Column(
            "image_count",
            Integer,
            nullable=True,
            comment="文生图张数（请求侧 n，上游无 usage 按请求结算）",
        ),
    )
    op.add_column(
        "request_log",
        Column(
            "image_size_tier",
            Integer,
            nullable=True,
            comment="文生图计费档最长边上界（像素；NULL 与 image_count 联读：image_count 有值时 NULL=命中无上界末档，image_count 亦空=非图片操作）",
        ),
    )
    op.add_column(
        "request_log",
        Column(
            "image_size",
            String(32),
            nullable=True,
            comment="文生图请求原始 size 串（如 1024x768，畸形原样保留；NULL=未传 size（计费按官方缺省 1024x1024 折档）或非图片操作，与 image_count 联读区分）",
        ),
    )
    op.create_table(
        "voice_mapping",
        Column("id", Integer, primary_key=True, autoincrement=True, comment="自增主键"),
        Column(
            "platform_id",
            String(64),
            nullable=False,
            comment="平台音色 id（voice_ 前缀+随机串，对外稳定引用）",
        ),
        Column(
            "display_name",
            String(255),
            nullable=False,
            comment="展示名（调用方起的名字，同一 Key 内唯一）",
        ),
        Column(
            "api_key_id",
            Integer,
            nullable=False,
            comment="归属 API Key（逻辑外键 → api_key.id）",
        ),
        Column(
            "engine_name",
            String(64),
            nullable=False,
            comment="引擎侧唯一名（t{租户}k{key}{随机}，网关生成永不示出；转发换名用）",
        ),
        Column(
            "deployment_id",
            String(64),
            nullable=True,
            comment="注册路由到的部署（逻辑外键 → model_deployment.id；音色存在该部署引擎卷）",
        ),
        Column(
            "endpoint_id",
            Integer,
            nullable=True,
            comment="注册落到的端点行（逻辑外键 → model_endpoint.id；删除转发按它解析，删了按部署兜底）",
        ),
        Column(
            "created_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
            comment="创建时间（ISO8601，带时区）",
        ),
        Column(
            "updated_at",
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
            comment="更新时间（ISO8601，带时区）",
        ),
        Index("uq_voice_mapping_platform_id", "platform_id", unique=True),
        Index("uq_voice_mapping_key_name", "api_key_id", "display_name", unique=True),
    )


def downgrade() -> None:
    op.drop_table("voice_mapping")
    op.drop_column("request_log", "image_size")
    op.drop_column("request_log", "image_size_tier")
    op.drop_column("request_log", "image_count")
    op.drop_column("request_log", "stt_seconds")
    op.drop_column("route", "image_tiers")
    op.drop_column("route", "stt_price_per_second")
