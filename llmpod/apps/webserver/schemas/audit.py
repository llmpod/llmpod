"""平台与租户的审计日志视图。"""

from __future__ import annotations

from pydantic import BaseModel, field_validator

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.audit_log import AuditLog


# 审计日志：detail 已脱敏（password/token→***），tenant 侧可见字段均安全；
# 租户侧查询已按 tenant_id 强制过滤，无跨租户泄露面。租户侧独立形状：
# actor_type（user|system，系统内部视角）与 tenant_id（本就=自己租户，冗余）不外露。
# action/resource_type 出参译为中文（audit_service 词表，未命中回退英文原串）；
# 筛选入参与 DB 存储仍是英文代码，不受影响。
class _AuditLogLabelMixin(BaseModel):
    """审计行展示文案：action/resource_type 响应时译为中文。"""

    @field_validator("action", mode="before", check_fields=False)
    @classmethod
    def _translate_action(cls, v):
        from llmpod.apps.webserver.services import audit as audit_service

        return audit_service.action_label(v)

    @field_validator("resource_type", mode="before", check_fields=False)
    @classmethod
    def _translate_resource_type(cls, v):
        from llmpod.apps.webserver.services import audit as audit_service

        return audit_service.resource_type_label(v)


_AUDIT_LABEL_DESCRIPTIONS = {
    "action": "操作（出参为中文名称；筛选入参与库存储仍为英文代码）",
    "resource_type": "资源类型（出参为中文名称；筛选入参与库存储仍为英文代码）",
}


class AuditLogOut(_AuditLogLabelMixin, orm_schema(AuditLog, descriptions=_AUDIT_LABEL_DESCRIPTIONS)):
    """审计日志（平台域视角）。"""


class AuditLogTenantOut(
    _AuditLogLabelMixin,
    orm_schema(
        AuditLog,
        exclude=["actor_type", "tenant_id"],
        descriptions={
            "actor_id": "操作者用户ID（含管理员代操作，操作者名见 actor_name）",
            **_AUDIT_LABEL_DESCRIPTIONS,
        },
    ),
):
    """审计日志（租户侧形状）。"""
