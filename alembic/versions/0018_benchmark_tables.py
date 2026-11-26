"""新增 benchmark_run：基准测试记录（配置与模型快照 + 汇总与时间窗口两个 JSONB）。

Revision ID: 0018_benchmark_tables
Revises: 0017_model_ngram_table
Create Date: 2026-11-26

一次基准测试一行。逐请求样本只在执行器内存里聚合、不落库（所有指标都是对样本的
纯内存计算，没有「事后从库重算」的消费者）；时间窗口不单独建表，内嵌在行上的
timeline 数组里（窗口永远跟自己的 run 一起读、一起删）。

id 按建表迁移的既有写法放在首列（同 0002_metric_engine_rollup）。空库走 create_all
建出的同名表 id 不在首列——这是全仓建表迁移与 ORM 列序之间早已存在的物理列序差异，
SQL 按列名取值，不影响使用。
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0018_benchmark_tables"
down_revision: Union[str, None] = "0017_model_ngram_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "benchmark_run",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, comment="主键ID（自增）"),
        sa.Column(
            "created_by_user_id",
            sa.Integer(),
            nullable=True,
            comment="创建人用户ID（逻辑外键 → user.id；系统创建为 NULL）",
        ),
        sa.Column(
            "created_by_username",
            sa.String(64),
            nullable=False,
            comment="创建人用户名快照（用户改名后报告仍可读）",
        ),
        sa.Column("mode", sa.String(16), nullable=False, comment="测试模式：ramp | fixed | agent"),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="queued",
            comment="状态：queued | running | stopping | stopped | completed | failed",
        ),
        sa.Column(
            "config",
            postgresql.JSONB(),
            nullable=False,
            comment="冻结的已校验配置（含执行器超时与负载构造参数）",
        ),
        sa.Column(
            "model_snapshot",
            postgresql.JSONB(),
            nullable=False,
            comment="模型信息卡 + 路由绑定 + 网关策略快照（不含密钥）",
        ),
        sa.Column(
            "statistics_version",
            sa.String(16),
            nullable=False,
            comment="统计口径版本（口径演进时递增，旧报告按自带版本解释）",
        ),
        sa.Column(
            "summary",
            postgresql.JSONB(),
            nullable=True,
            comment="全程汇总（运行期随落库周期刷新，终态定稿；未起跑为 NULL）",
        ),
        sa.Column(
            "timeline",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
            comment="时间窗口数组（每元素一窗的元数据与聚合；尾窗随落库周期刷新，终态冻结）",
        ),
        sa.Column(
            "planned_requests",
            sa.Integer(),
            nullable=True,
            comment="计划请求数（仅 agent；其余模式为 NULL）",
        ),
        sa.Column(
            "planned_duration_seconds",
            sa.Integer(),
            nullable=True,
            comment="计划时长秒数（仅 ramp / fixed；agent 为 NULL）",
        ),
        sa.Column(
            "error_kind",
            sa.String(32),
            nullable=True,
            comment="失败原因类别：executor_lost | executor_hung | executor_error",
        ),
        sa.Column("error_message", sa.Text(), nullable=True, comment="失败原因说明"),
        sa.Column(
            "executor_info",
            postgresql.JSONB(),
            nullable=True,
            comment="执行器标识：控制平面主机 / pid / 版本 / 连接池上限 / 事件循环延迟摘要",
        ),
        sa.Column(
            "heartbeat_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="执行器心跳（随落库周期刷新；看门狗据此判执行协程卡死）",
        ),
        sa.Column(
            "idempotency_key",
            sa.String(64),
            nullable=True,
            comment="创建幂等键（Idempotency-Key 请求头，防重复创建）",
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="开始发压时间（UTC；未起跑为 NULL）",
        ),
        sa.Column(
            "finished_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="到达终态的时间（UTC；未结束为 NULL）",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="创建时间（ISO8601，带时区）",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
            comment="更新时间（ISO8601，带时区）",
        ),
        sa.CheckConstraint("mode IN ('ramp', 'fixed', 'agent')", name="ck_benchmark_run_mode"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'stopping', 'stopped', 'completed', 'failed')",
            name="ck_benchmark_run_status",
        ),
        sa.CheckConstraint(
            "error_kind IS NULL OR error_kind IN ('executor_lost', 'executor_hung', 'executor_error')",
            name="ck_benchmark_run_error_kind",
        ),
    )
    op.create_index("idx_benchmark_run_status", "benchmark_run", ["status"])
    op.create_index("uq_benchmark_run_idempotency_key", "benchmark_run", ["idempotency_key"], unique=True)
    # 同一时刻至多一个未结束的测试：部分唯一索引在数据库层面兜住并发创建——两个
    # 创建请求同时通过「没有在跑的测试」检查时，后提交的那个撞唯一约束
    op.create_index(
        "uq_benchmark_run_single_active",
        "benchmark_run",
        [sa.text("(TRUE)")],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running', 'stopping')"),
    )


def downgrade() -> None:
    op.drop_index("uq_benchmark_run_single_active", table_name="benchmark_run")
    op.drop_index("uq_benchmark_run_idempotency_key", table_name="benchmark_run")
    op.drop_index("idx_benchmark_run_status", table_name="benchmark_run")
    op.drop_table("benchmark_run")
