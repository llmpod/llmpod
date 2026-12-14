"""Route/RequestLog Realtime 会话计价与计量列（Realtime WebSocket 批次）。

Revision ID: 0027_realtime_audio_columns
Revises: 0026_multimodal_pricing_columns
Create Date: 2026-12-11

Realtime WS 面（/v1/realtime 实时转写 / 双工对话，2026-12-11 方案 human-docs
2026-12-11-Realtime网关方案.md）的计价与计量落库（计费口径已拍板：按模态
分段、音频秒为主价）：

- ``route.audio_input_price_per_second`` / ``route.audio_output_price_per_second``：
  Realtime 对话会话（全双工/分轮）的音频输入/输出秒价（元/秒）。转写会话
  （intent=transcription）不走这两列——复用 0026 的 ``stt_price_per_second``
  只收输入秒。文本段复用既有 per_mtok 两列；图片出向后续批次入位（image_tiers
  口径）。
- ``request_log.audio_input_seconds`` / ``request_log.audio_output_seconds``：
  每轮（response.done / transcription.done 边界）落一行的双向音频秒数，网关
  WS 泵按 PCM 字节折秒的精确值（结算依据；与 stt_seconds 分管道——REST STT
  与 Realtime 口径不混）。

新列全部可空、默认 NULL（= 不计费 / 非 Realtime 操作），存量行为不变。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import Column, Numeric

# revision identifiers, used by Alembic.
revision: str = "0027_realtime_audio_columns"
down_revision: Union[str, None] = "0026_multimodal_pricing_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "route",
        Column(
            "audio_input_price_per_second",
            Numeric(12, 6),
            nullable=True,
            comment="Realtime 会话音频输入秒价（元/秒；对话会话的用户语音段，空=不计费）",
        ),
    )
    op.add_column(
        "route",
        Column(
            "audio_output_price_per_second",
            Numeric(12, 6),
            nullable=True,
            comment="Realtime 会话音频输出秒价（元/秒；对话会话的模型语音段，空=不计费）",
        ),
    )
    op.add_column(
        "request_log",
        Column(
            "audio_input_seconds",
            Numeric(10, 3),
            nullable=True,
            comment="Realtime 会话本轮音频输入秒数（网关按 PCM 字节折秒；非 Realtime 操作为空）",
        ),
    )
    op.add_column(
        "request_log",
        Column(
            "audio_output_seconds",
            Numeric(10, 3),
            nullable=True,
            comment="Realtime 会话本轮音频输出秒数（转写会话无输出，与 0 秒同不落行；非 Realtime 操作为空）",
        ),
    )


def downgrade() -> None:
    op.drop_column("request_log", "audio_output_seconds")
    op.drop_column("request_log", "audio_input_seconds")
    op.drop_column("route", "audio_output_price_per_second")
    op.drop_column("route", "audio_input_price_per_second")
