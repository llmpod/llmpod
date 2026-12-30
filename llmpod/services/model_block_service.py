"""网关授权与管理端共用的租户模型封禁查询。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.models import TenantModelBlock


async def active_blocked_route_ids(db: AsyncSession, tenant_id: int) -> set[int]:
    """该租户当前生效的封禁路由 ID 集（status=active；已解封/Inactive 不计）。

    「published − 生效封禁 = 租户可用模型」的口径唯一定义处——租户模型路由、
    租户看板等消费方都经此取封禁集，不各自复写 block 查询语义。
    """
    rows = (
        await db.execute(
            select(TenantModelBlock.route_id).where(
                TenantModelBlock.tenant_id == tenant_id,
                TenantModelBlock.status == "active",
            )
        )
    ).scalars()
    return set(rows)
