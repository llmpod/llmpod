"""系统配置。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.system_config import SystemConfig

SystemConfigOut: type[BaseModel] = orm_schema(SystemConfig)


class UpdateSystemConfigRequest(BaseModel):
    value: dict = Field(..., description="配置值（JSON 对象）")
    description: str | None = Field(None, description="配置说明，可空")


class ConfigUpdateData(BaseModel):
    """系统配置更新回执（更新或创建）。"""

    key: str = Field(..., description="配置键名")
    updated: bool = Field(True, description="更新是否生效")
