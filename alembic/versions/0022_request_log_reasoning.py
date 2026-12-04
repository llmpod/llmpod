"""request_log 新增 reasoning_tokens 列 + protocol/operation 枚举注释补 responses。

Revision ID: 0022_request_log_reasoning
Revises: 0021_deploy_log_crash_log_step
Create Date: 2026-12-03

数据面新增 OpenAI Responses API（/v1/responses）：计费口径 output_tokens 已含推理
token（整量按输出价），reasoning_tokens 只作落账明细列（仅 responses 协议回填，
chat/anthropic 面不受影响，NULL=协议无此口径）。顺带补三处列注释枚举：
request_log.protocol/operation、model_endpoint.protocol 增 responses，
request_log.finish_reason 增 responses 的 incomplete_details.reason 口径
（存量库不会自动获得注释变更，需显式 alter_column）。
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0022_request_log_reasoning"
down_revision: Union[str, None] = "0021_deploy_log_crash_log_step"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "request_log",
        sa.Column(
            "reasoning_tokens",
            sa.Integer(),
            nullable=True,
            comment="推理 token（responses 的 output 子集，output_tokens 已含）；NULL=协议无此口径或未上报",
        ),
    )
    op.alter_column(
        "request_log",
        "protocol",
        existing_type=sa.String(length=32),
        existing_nullable=True,
        comment="协议：openai | anthropic | responses",
    )
    op.alter_column(
        "request_log",
        "operation",
        existing_type=sa.String(length=32),
        existing_nullable=False,
        comment="操作：chat.completions | anthropic.messages | responses | embeddings | rerank",
    )
    op.alter_column(
        "model_endpoint",
        "protocol",
        existing_type=sa.String(length=50),
        existing_nullable=False,
        comment="协议：openai | anthropic | responses（一协议一条记录）",
    )
    op.alter_column(
        "request_log",
        "finish_reason",
        existing_type=sa.String(length=32),
        existing_nullable=True,
        comment="上游结束原因原样存（openai finish_reason / anthropic stop_reason / responses incomplete_details.reason；length、max_tokens、max_output_tokens = 被输出上限截断）",
    )


def downgrade() -> None:
    op.drop_column("request_log", "reasoning_tokens")
    op.alter_column(
        "request_log",
        "finish_reason",
        existing_type=sa.String(length=32),
        existing_nullable=True,
        comment="上游结束原因原样存（openai finish_reason / anthropic stop_reason；length/max_tokens = 被输出上限截断）",
    )
    op.alter_column(
        "model_endpoint",
        "protocol",
        existing_type=sa.String(length=50),
        existing_nullable=False,
        comment="协议：openai | anthropic（一协议一条记录）",
    )
    op.alter_column(
        "request_log",
        "protocol",
        existing_type=sa.String(length=32),
        existing_nullable=True,
        comment="协议：openai | anthropic",
    )
    op.alter_column(
        "request_log",
        "operation",
        existing_type=sa.String(length=32),
        existing_nullable=False,
        comment="操作：chat.completions | anthropic.messages | embeddings | rerank",
    )
