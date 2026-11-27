"""副本/端点状态枚举加 stopped：计划内停止不再投影成 down 并回填历史。

Revision ID: 0020_replica_endpoint_stopped
Revises: 0019_benchmark_planned_bigint
Create Date: 2026-11-27

停止部署完成后，副本/端点此前被投影成 down，前端把 down 渲染为「异常」——计划内
停止被当成了故障。本迁移给两层状态枚举扩 stopped 值（CHECK 重建），投影层对
stopped 部署整层收敛 stopped（不走引擎推导）；并把存量库中已停止部署名下的
down 记录回填成 stopped，让历史停止的部署详情立即恢复正常显示。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0020_replica_endpoint_stopped"
down_revision: Union[str, None] = "0019_benchmark_planned_bigint"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STOPPED_DEPLOYMENTS = "SELECT deployment_id FROM model_deployment WHERE status = 'stopped'"


def upgrade() -> None:
    op.drop_constraint("ck_model_deployment_replica_status", "model_deployment_replica", type_="check")
    op.create_check_constraint(
        "ck_model_deployment_replica_status",
        "model_deployment_replica",
        "status IN ('provisioning', 'serving', 'down', 'stopped')",
    )
    op.drop_constraint("ck_model_endpoint_health", "model_endpoint", type_="check")
    op.create_check_constraint(
        "ck_model_endpoint_health",
        "model_endpoint",
        "health_status IN ('healthy', 'degraded', 'down', 'stopped')",
    )
    op.execute(
        "UPDATE model_deployment_replica SET status = 'stopped' "
        f"WHERE status = 'down' AND deployment_id IN ({_STOPPED_DEPLOYMENTS})"
    )
    op.execute(
        "UPDATE model_endpoint SET health_status = 'stopped' "
        f"WHERE health_status = 'down' AND deployment_id IN ({_STOPPED_DEPLOYMENTS})"
    )
    op.alter_column(
        "model_deployment_replica",
        "status",
        comment="投影状态：provisioning | serving | down | stopped（份内全部引擎 ready ⇔ serving；任一死 ⇔ down；部署停止整层收敛 stopped）",
    )
    op.alter_column(
        "model_endpoint",
        "health_status",
        comment="健康状态：healthy | degraded | down | stopped（本地部署停止后投影收敛 stopped）",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE model_deployment_replica SET status = 'down' "
        f"WHERE status = 'stopped' AND deployment_id IN ({_STOPPED_DEPLOYMENTS})"
    )
    op.execute(
        "UPDATE model_endpoint SET health_status = 'down' "
        f"WHERE health_status = 'stopped' AND deployment_id IN ({_STOPPED_DEPLOYMENTS})"
    )
    op.drop_constraint("ck_model_endpoint_health", "model_endpoint", type_="check")
    op.create_check_constraint(
        "ck_model_endpoint_health",
        "model_endpoint",
        "health_status IN ('healthy', 'degraded', 'down')",
    )
    op.drop_constraint("ck_model_deployment_replica_status", "model_deployment_replica", type_="check")
    op.create_check_constraint(
        "ck_model_deployment_replica_status",
        "model_deployment_replica",
        "status IN ('provisioning', 'serving', 'down')",
    )
    op.alter_column(
        "model_deployment_replica",
        "status",
        comment="投影状态：provisioning | serving | down（份内全部引擎 ready ⇔ serving；任一死 ⇔ down）",
    )
    op.alter_column(
        "model_endpoint",
        "health_status",
        comment="健康状态：healthy | degraded | down",
    )
