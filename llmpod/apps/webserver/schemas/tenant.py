"""租户与模型访问范围。"""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.tenant import Tenant

TenantOut: type[BaseModel] = orm_schema(Tenant)


class BlockedModelOut(BaseModel):
    """被封禁的模型（已解析：路由ID + 模型名 + 类别），前端无需再查 publishes 全集映射。

    由 ``enrich_tenants`` 装配：封禁行 join 路由表解析出名称/类别。
    """

    route_id: int = Field(..., description="路由ID")
    name: str = Field(..., description="模型名（对外别名 = route.name）")
    model_type: str = Field(..., description="模型类别（llm|embedding|rerank|...）")


class TenantDetailOut(TenantOut):
    """租户 + 用户 / 角色统计（聚合）。

    ``user_count`` / ``role_count`` 由 ``enrich_tenants``（tenant_service）装配。
    """

    user_count: int = Field(default=0, description="租户下用户总数（聚合装配）")
    role_count: int = Field(default=0, description="租户下角色总数（聚合装配）")
    balance: Decimal = Field(default=Decimal("0"), description="总余额（元，聚合装配）")
    frozen_balance: Decimal = Field(default=Decimal("0"), description="在途冻结（元，聚合装配）")
    available: Decimal = Field(default=Decimal("0"), description="可用余额（元，= balance - frozen_balance）")
    blocked_models: list[BlockedModelOut] = Field(
        default_factory=list,
        description="本租户被封禁的模型列表（已解析 route_id+名称+类别，聚合装配，默认放行其余全部）",
    )


class CreateTenantRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128, description="租户名称（唯一）")
    admin_username: str = Field(..., max_length=64, description="租户超级管理员用户名（全局唯一，登录用）")
    admin_password: str = Field(..., description="租户超级管理员登录密码（明文传入，服务端哈希存储）")
    admin_email: str | None = Field(None, max_length=128, description="租户超级管理员邮箱（租户内唯一，可空）")
    admin_phone: str | None = Field(None, max_length=32, description="租户超级管理员手机号，可空")
    blocked_route_ids: list[int] | None = Field(
        None, description="封禁的路由ID列表（可选；默认放行全部已发布路由，此列表为封禁例外）"
    )


class UpdateTenantRequest(BaseModel):
    name: str | None = Field(None, description="租户名称（唯一）；不传则不修改")
    status: str | None = Field(None, description="租户状态：active | disabled；不传则不修改")
    blocked_route_ids: list[int] | None = Field(
        None, description="封禁的路由ID列表（全量替换语义；不传则不修改，传空列表=清空封禁）"
    )


class TenantDeleteData(BaseModel):
    """删除租户回执（级联清该租户用户/角色及授权关联）。"""

    id: int = Field(..., description="被删租户ID")
    deleted: bool = Field(True, description="删除是否生效")


class TenantOverviewTrendOut(BaseModel):
    """租户概览·消费趋势系列（单租户）。"""

    tenant_id: int = Field(..., description="租户ID")
    tenant_name: str = Field(..., description="租户名称")
    data: list[float] = Field(..., description="逐日消费额（元，与共享 X 轴 dates 对位；空日为 0）")


class TenantOverviewBalanceOut(BaseModel):
    """租户概览·余额 Top 行。"""

    tenant_id: int = Field(..., description="租户ID")
    tenant_name: str = Field(..., description="租户名称")
    balance: Decimal = Field(..., description="总余额（元）")
    available: Decimal = Field(..., description="可用余额（元，= balance - frozen_balance）")


class TenantOverviewOut(BaseModel):
    """租户概览页整屏聚合（单请求）。"""

    total_tenants: int = Field(..., description="租户总数（不含平台租户）")
    active_tenants: int = Field(..., description="正常租户数（status=active）")
    disabled_tenants: int = Field(..., description="禁用租户数（status=disabled）")
    total_users: int = Field(..., description="租户用户总数（平台用户不计）")
    dates: list[str] = Field(..., description="消费趋势共享 X 轴（近 days 天 ISO 日期）")
    consume_trend: list[TenantOverviewTrendOut] = Field(..., description="消费趋势 top_n（按窗口消费总额降序）")
    balance_top: list[TenantOverviewBalanceOut] = Field(..., description="余额 top_n（按可用余额降序）")


class TenantInfo(BaseModel):
    id: int | None = Field(None, description="租户ID")
    name: str = Field("Unknown", description="租户名称")
    status: str = Field("unknown", description="租户状态")


class TenantProfileData(BaseModel):
    tenant: TenantInfo = Field(..., description="租户基本信息")
    user_count: int = Field(..., description="该租户下的用户数量")
    balance: Decimal = Field(Decimal("0"), description="总余额（元）")
    frozen_balance: Decimal = Field(Decimal("0"), description="在途冻结（元）")
    available: Decimal = Field(Decimal("0"), description="可用余额（元，= balance - frozen_balance）")
