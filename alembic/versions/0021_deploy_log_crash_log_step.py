"""deploy_log.step 词表补 crash_log：崩溃现场引擎日志摘要行的步骤值。

Revision ID: 0021_deploy_log_crash_log_step
Revises: 0020_replica_endpoint_stopped
Create Date: 2026-12-01

重建下发前抢救引擎崩溃日志，按实例落一条 deploy_log（step=crash_log，摘要进 extra.engine_log）。
step 无 DB CHECK（应用层白名单 ``_KNOWN_STEPS`` 从 DeployStep 枚举取，代码侧已含新值），本迁移
只把列注释补齐——存量库不会自动获得注释变更，需显式 alter_column。
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021_deploy_log_crash_log_step"
down_revision: Union[str, None] = "0020_replica_endpoint_stopped"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "deploy_log",
        "step",
        existing_type=sa.String(length=32),
        existing_nullable=False,
        comment="步骤：queued/staging_model/pull_image/start_head/head_health_check/start_workers/worker_health_check/finalize/running/submit/start/stop/stopping/start_instance/crash_log/orchestration",
    )


def downgrade() -> None:
    op.alter_column(
        "deploy_log",
        "step",
        existing_type=sa.String(length=32),
        existing_nullable=False,
        comment="步骤：queued/staging_model/pull_image/start_head/head_health_check/start_workers/worker_health_check/finalize/running/submit/start/stop/stopping/start_instance/orchestration",
    )
