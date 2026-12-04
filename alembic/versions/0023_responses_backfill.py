"""存量 RUNNING 部署一次性补齐 responses 协议端点行（数据迁移）。

Revision ID: 0023_responses_backfill
Revises: 0022_request_log_reasoning
Create Date: 2026-12-04

responses 面（/v1/responses）上线时，存量 running 部署不会重跑 finalize 投影
（controller 只驱动 CREATING/终态/SCALING/自愈）——本迁移随版本升级一次性补齐：
逐副本以既有协议行为模板复制 api_base/served_model/展示名等（部署未重启，地址
未变，path 按生成类×responses 派生），绑定跟随模板行已挂的路由（weight=1/
priority=0，与 finalize 自动发布的成员取相同值，手动发布的路由同样跟随）。

刻意的规则快照（保持 revision 自包含、不 import 运行时代码）：引擎版本地板
（vllm 0.15.0 / sglang 0.5.1，0.14.2/0.5.0 无——tag 源码逐版核验）与生成类类别
清单（llm/multimodal，对齐 ModelType.is_generative）在本文件内自持。**发版后
地板若放宽，已升级的库不会重跑本迁移**——需另写迁移或重启受影响部署；运行期
的规则权威始终在引擎适配器（protocol_floors / protocols_for）。幂等：只补缺失
行，重跑 no-op；版本未知（spec 未写 image_tag）保守放行，与运行期口径一致。

downgrade 删除本地部署（deployment_id 非空）的全部 responses 端点行及其绑定，
属特性整体回退语义（含升级后由 finalize 新建的面）；外部登记端点不受影响。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = "0023_responses_backfill"
down_revision: Union[str, None] = "0022_request_log_reasoning"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 引擎版本地板快照（权威来源：engine/vllm.py、engine/sglang.py 的 protocol_floors，
# 含核验证据注释；此处自持一份防 import 运行时代码）
_FLOORS = {"vllm": "0.15.0", "sglang": "0.5.1"}
# 生成类类别快照（权威来源：ModelType.is_generative）
_GENERATIVE = ("llm", "multimodal")
_PROTOCOL = "responses"


def _version_key(v: str) -> tuple[int, ...]:
    """版本号 → 可比较整数元组（与运行期 image_catalog.version_key 同算法）。

    '0.15.0'→(0,15,0)；'0.5.12.post1' 的非数字后缀按 0 参与比较。
    """
    parts: list[int] = []
    for tok in str(v).replace("rc", ".").split("."):
        digits = "".join(ch for ch in tok if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def upgrade() -> None:
    conn = op.get_bind()
    deps = conn.execute(
        text(
            'SELECT d.deployment_id, d.engine, d.spec->>\'image_tag\' AS tag, m.model_type '
            'FROM model_deployment d JOIN "model" m ON m.id = d.model_id '
            "WHERE d.status = 'running'"
        )
    ).fetchall()
    for dep in deps:
        floor = _FLOORS.get(dep.engine)
        if floor is None or dep.model_type not in _GENERATIVE:
            continue
        # 版本未知（未显式选 image_tag）保守放行——与运行期 protocols_for 口径一致
        if dep.tag and _version_key(dep.tag) < _version_key(floor):
            continue
        # 补端点行：每副本取一个既有协议行为模板（DISTINCT ON 取 id 最小者，一副本内
        # 各协议行的地址/展示名一致），只补缺失（NOT EXISTS 幂等）
        # 常量（协议名/子路径）以字面量内插：asyncpg 对同一参数出现在 SELECT 列表
        # （无类型上下文）与 WHERE（varchar 推断）会报 AmbiguousParameterError；
        # 值是本文件模块常量，无注入面
        conn.execute(
            text(
                f"""
                INSERT INTO model_endpoint (
                    deployment_id, model_deployment_replica_id, instance_id, engine_type,
                    protocol, api_base, path, api_key, served_model, name, provider_name,
                    context_window, operations, capabilities, enabled, health_status,
                    created_at, updated_at
                )
                SELECT DISTINCT ON (me.model_deployment_replica_id)
                    me.deployment_id, me.model_deployment_replica_id, me.instance_id, me.engine_type,
                    '{_PROTOCOL}', me.api_base, '{_PROTOCOL}', me.api_key, me.served_model, me.name, me.provider_name,
                    me.context_window, me.operations, me.capabilities, me.enabled, me.health_status,
                    now(), now()
                FROM model_endpoint me
                WHERE me.deployment_id = :dep
                  AND NOT EXISTS (
                      SELECT 1 FROM model_endpoint e2
                      WHERE e2.deployment_id = :dep
                        AND e2.model_deployment_replica_id = me.model_deployment_replica_id
                        AND e2.protocol = '{_PROTOCOL}'
                  )
                ORDER BY me.model_deployment_replica_id, me.id
                """
            ),
            {"dep": dep.deployment_id},
        )
        # 绑定跟随：本部署的 responses 端点 append 进同部署既有端点已挂的路由（幂等）
        conn.execute(
            text(
                f"""
                INSERT INTO route_binding (route_id, endpoint_id, weight, priority, enabled, created_at, updated_at)
                SELECT DISTINCT rb.route_id, ne.id, 1, 0, true, now(), now()
                FROM model_endpoint ne
                JOIN model_endpoint sib
                  ON sib.deployment_id = ne.deployment_id AND sib.id != ne.id
                JOIN route_binding rb ON rb.endpoint_id = sib.id
                WHERE ne.deployment_id = :dep AND ne.protocol = '{_PROTOCOL}'
                  AND NOT EXISTS (
                      SELECT 1 FROM route_binding rb2
                      WHERE rb2.route_id = rb.route_id AND rb2.endpoint_id = ne.id
                  )
                """
            ),
            {"dep": dep.deployment_id},
        )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        text(
            "DELETE FROM route_binding WHERE endpoint_id IN "
            f"(SELECT id FROM model_endpoint WHERE protocol = '{_PROTOCOL}' AND deployment_id IS NOT NULL)"
        )
    )
    conn.execute(
        text(f"DELETE FROM model_endpoint WHERE protocol = '{_PROTOCOL}' AND deployment_id IS NOT NULL")
    )
