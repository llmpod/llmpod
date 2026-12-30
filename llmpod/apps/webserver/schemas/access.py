"""用户、角色与权限。"""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from llmpod.apps.webserver.models.user import User
from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.permission.models import Permission, Role

UserOut: type[BaseModel] = orm_schema(User, exclude=["password_hash", "auth_version"])
PermissionOut: type[BaseModel] = orm_schema(Permission)
RoleOut: type[BaseModel] = orm_schema(Role, exclude=["created_at", "updated_at"])


class UserDetailOut(UserOut):
    """用户 + 已绑定的角色ID列表 + 所属租户余额（关联装配）。

    ``role_ids`` 由 ``enrich_users_role_ids``（user_service）装配；
    ``tenant_*`` 由 ``enrich_users_tenant_balance``（user_service）装配。
    """

    role_ids: list[int] = Field(default=[], description="用户已绑定的角色ID列表（来自 user_role 关联，路由装配）")
    tenant_balance: Decimal = Field(default=Decimal("0"), description="所属租户总余额（元，聚合装配）")
    tenant_frozen_balance: Decimal = Field(default=Decimal("0"), description="所属租户在途冻结（元，聚合装配）")
    tenant_available: Decimal = Field(
        default=Decimal("0"), description="所属租户可用余额（元，= balance - frozen_balance）"
    )


class RoleDetailOut(RoleOut):
    """角色 + 已授权的权限ID列表（来自 role_permission 关联）。

    ``permission_ids`` 由 ``enrich_roles_permission_ids``（permission.service）装配。
    """

    permission_ids: list[int] = Field(
        default=[], description="角色已授权的权限ID列表（来自 role_permission 关联，路由装配）"
    )


class CreateRoleRequest(BaseModel):
    name: str = Field(..., description="角色名称（展示用）")


class UpdateRoleRequest(BaseModel):
    name: str | None = Field(None, description="角色名称（展示用）；不传则不修改")


class RoleDeleteData(BaseModel):
    """删除角色回执。"""

    id: int = Field(..., description="被删角色ID")
    deleted: bool = Field(True, description="删除是否生效")


class ReplaceRolePermissionsRequest(BaseModel):
    permission_ids: list[int] = Field(..., description="目标权限ID全集（全量替换，去重写入）")


class RolePermissionsData(BaseModel):
    """角色权限全量替换回执。"""

    role_id: int = Field(..., description="角色ID")
    permission_ids: list[int] = Field(default_factory=list, description="替换后的权限ID列表")


class PermissionRevokeData(BaseModel):
    """回收角色单个权限回执。"""

    role_id: int = Field(..., description="角色ID")
    permission_id: int = Field(..., description="权限ID")
    revoked: bool = Field(True, description="撤销是否生效")


class AssignUserRolesRequest(BaseModel):
    role_ids: list[int] = Field(..., description="待追加的角色ID列表（幂等，已持有则不重复插入）")


class RolesAssignData(BaseModel):
    """给用户授予角色回执。"""

    user_id: int = Field(..., description="用户ID")
    added: list[int] = Field(default_factory=list, description="新授予的角色ID列表（已持有的跳过）")


class UserRoleRevokeData(BaseModel):
    """回收用户单个角色回执。"""

    user_id: int = Field(..., description="用户ID")
    role_id: int = Field(..., description="角色ID")
    revoked: bool = Field(True, description="撤销是否生效")


class CreateTenantRoleRequest(BaseModel):
    name: str = Field(..., description="角色名称（展示用）")


class UpdateTenantRoleRequest(BaseModel):
    name: str | None = Field(None, description="角色名称（展示用）；不传则不修改")


class CreateUserRequest(BaseModel):
    username: str = Field(..., max_length=64, description="用户名（全局唯一，登录用）")
    password: str = Field(..., description="登录密码（明文传入，服务端哈希存储）")
    email: str | None = Field(None, max_length=128, description="邮箱（租户内唯一，可空）")
    phone: str | None = Field(None, max_length=32, description="手机号，可空")
    role_ids: list[int] = Field(..., description="初始角色ID列表（去重写入，需为已存在的角色）")


class UpdateUserRequest(BaseModel):
    password: str | None = Field(None, description="新密码（明文传入，服务端哈希后覆盖）；不传则不改密")
    email: str | None = Field(None, max_length=128, description="邮箱（租户内唯一，可空）；不传或传空串则清空")
    phone: str | None = Field(None, max_length=32, description="手机号，可空；不传或传空串则清空")
    status: str | None = Field(None, description="用户状态：active | disabled；不传则不修改")


class UserDeleteData(BaseModel):
    """删除用户回执。"""

    id: int = Field(..., description="被删用户ID")
    deleted: bool = Field(True, description="删除是否生效")


class CreateTenantUserRequest(BaseModel):
    username: str = Field(..., max_length=64, description="用户名（全局唯一，登录用）")
    password: str = Field(..., description="登录密码（明文传入，服务端哈希存储）")
    email: str | None = Field(None, max_length=128, description="邮箱，可空")
    phone: str | None = Field(None, max_length=32, description="手机号，可空")
    role_ids: list[int] = Field(..., description="初始角色ID列表（去重写入，需为已存在的角色）")


class UpdateTenantUserRequest(BaseModel):
    password: str | None = Field(None, description="新密码（明文传入，服务端哈希后覆盖）；不传则不改密")
    email: str | None = Field(None, max_length=128, description="邮箱，可空；不传或传空串则清空")
    phone: str | None = Field(None, max_length=32, description="手机号，可空；不传或传空串则清空")
    status: str | None = Field(None, description="用户状态：active | disabled；不传则不修改")
