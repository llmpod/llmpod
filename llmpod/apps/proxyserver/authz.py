"""API 网关授权（AuthZ）：请求管道第 2 级。

检查顺序（快失败）：allowed_models（空=全部模型可用）→ 发布态 →
（租户 Key）TenantModelBlock active 封禁 + 租户未冻结。租户授权优先使用配置快照，
快照尚未覆盖的租户回源 PG 点查。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.proxyserver.authn import ApiKeyContext
from llmpod.apps.proxyserver.snapshot import RouteEntry
from llmpod.models import Tenant
from llmpod.services.model_block_service import active_blocked_route_ids


class AuthorizationError(Exception):
    """授权失败（路由层转 403，body 注明原因）。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def authorize(runtime, db: AsyncSession, ctx: ApiKeyContext, entry: RouteEntry) -> None:
    """授权校验；不通过 raise AuthorizationError。

    已加载租户的封禁（包括首条封禁）和状态变更在下次成功刷新快照后生效，
    默认每 3 秒轮询一次。
    """
    if ctx.allowed_models and entry.name not in ctx.allowed_models:
        raise AuthorizationError(f"model {entry.name!r} not allowed for this api key")

    if entry.status != "published":
        raise AuthorizationError(f"model {entry.name!r} is not published")

    if ctx.tenant_id is None:
        return  # 平台 Key 跳过租户封禁校验

    snapshot = runtime.snapshot
    tenant_status = snapshot.tenant_statuses.get(ctx.tenant_id)
    blocked = snapshot.tenant_blocked_routes.get(ctx.tenant_id)
    # 状态表覆盖全部已加载租户，封禁表只存非空集合。已知租户缺少封禁记录即无封禁。
    if blocked is None and tenant_status is None:
        blocked = await active_blocked_route_ids(db, ctx.tenant_id)
    if blocked and entry.route_id in blocked:
        raise AuthorizationError(f"model {entry.name!r} blocked for tenant")

    if tenant_status is None:
        row = await db.get(Tenant, ctx.tenant_id)
        tenant_status = row.status if row is not None else "missing"
    if tenant_status != "active":
        raise AuthorizationError("tenant disabled")
