"""平台与租户的请求日志视图。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.request_log import RequestLog

# 两个视图由同一张表生成，显式命名以区分 OpenAPI 中的列表项和分页响应。
# 仅管理员可见上游身份、端点拓扑、原始用量和排障信息（含选路原因与上游错误原文）。
RequestLogOut: type[BaseModel] = orm_schema(
    RequestLog,
    name="RequestLogOut",
    exclude=[
        "provider_name",
        "endpoint_id",
        "served_model",
        "engine",
        "upstream_type",
        "upstream_usage",
        "route_reason",
        "error_detail",
    ],
)
RequestLogAdminOut: type[BaseModel] = orm_schema(RequestLog, name="RequestLogAdminOut")


class RequestLogDetailOut(RequestLogOut):
    """计量行 + 请求/响应 body（详情接口读 BodyStore 块还原）。租户侧视图。"""

    request_body: Any = Field(default=None, description="请求体（BodyStore 块还原）")
    response_body: Any = Field(default=None, description="响应体快照（BodyStore 块还原）")


class RequestLogAdminDetailOut(RequestLogAdminOut):
    """计量行 + 请求/响应 body（管理员侧视图，含上游供应商/端点字段）。"""

    request_body: Any = Field(default=None, description="请求体（BodyStore 块还原）")
    response_body: Any = Field(default=None, description="响应体快照（BodyStore 块还原）")
