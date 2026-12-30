"""登录、会话及个人账号。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from llmpod.apps.webserver.auth.session import SessionData


class LogoutData(BaseModel):
    """登出结果。"""

    logged_out: bool


class PasswordChangedData(BaseModel):
    """改密结果（成功即要求前端跳登录）。"""

    changed: bool


class LoginRequest(BaseModel):
    username: str = Field(..., description="用户名")
    password: str = Field(..., description="登录密码")


class ChangePasswordRequest(BaseModel):
    """自助改密请求（用户中心）：只作用于当前会话用户，不收 user_id。"""

    old_password: str = Field(..., min_length=1, description="当前密码（校验通过才允许修改）")
    new_password: str = Field(..., min_length=1, max_length=128, description="新密码（明文传入，服务端哈希存储）")


class LoginData(BaseModel):
    token: str = Field(..., description="访问令牌（后续请求放入 Authorization: Bearer <token>）")
    user_id: int = Field(..., description="用户ID")
    username: str = Field(..., description="用户名")
    role_codes: list[str] = Field(default_factory=list, description="用户拥有的角色编码")
    access_domain: str = Field(..., description="访问域：platform=平台/管理端 | tenant=租户端")
    is_superuser: bool = Field(..., description="是否为超级管理员")


class UserInfoData(SessionData):
    """/me 回执——继承 SessionData（会话载体即用户可见信息，字段唯一定义处）。"""


class MenuItemOut(BaseModel):
    """菜单条目的附加属性——目前只有开关标注。

    展示属性（title / 排序）由前端路由表自持，接口只下发「能不能看」与
    「开没开」，避免两侧菜单文案漂移。
    """

    enabled: bool = Field(
        ...,
        description="该菜单是否启用",
    )


class UserMenusUpdateRequest(BaseModel):
    """自助修改本人菜单开关请求体：disabled 即最终态，空列表 = 全部启用。"""

    disabled: list[str] = Field(
        default_factory=list,
        description="要隐藏的菜单路径；提交后替换当前隐藏列表",
    )


class UserMenusState(BaseModel):
    """自助修改后的本人菜单开关态回显。"""

    user_id: int = Field(..., description="用户ID（即当前会话用户）")
    disabled: list[str] = Field(..., description="当前隐藏的菜单路径")
