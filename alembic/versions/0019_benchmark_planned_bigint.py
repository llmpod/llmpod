"""benchmark_run 的两个计划值列 integer → bigint。

Revision ID: 0019_benchmark_planned_bigint
Revises: 0018_benchmark_tables
Create Date: 2026-11-27

计划请求数 = 会话数 × 轮数 × 每轮调用数，计划时长 = 阶段数 × 每级秒数——都是从配置乘出来的，
而配置项不再设上限。32 位整数只能存到约 21 亿，会话数与轮数稍大就溢出，创建时被数据库以
「integer out of range」拒绝。换成 64 位。

PostgreSQL 把 integer 改成 bigint 是原地的元数据变更，已有的值都在两种类型的范围内，不需要
重写表数据。
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0019_benchmark_planned_bigint"
down_revision: Union[str, None] = "0018_benchmark_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "benchmark_run"
_COLUMNS = ("planned_requests", "planned_duration_seconds")


def upgrade() -> None:
    for column in _COLUMNS:
        op.alter_column(
            _TABLE,
            column,
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=True,
        )


def downgrade() -> None:
    for column in _COLUMNS:
        op.alter_column(
            _TABLE,
            column,
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=True,
        )
