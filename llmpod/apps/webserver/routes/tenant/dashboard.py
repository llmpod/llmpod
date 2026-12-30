"""租户端数据看板路由（控制台整屏聚合）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.webserver.auth.deps import current_tenant_id, require_permission
from llmpod.apps.webserver.schemas import Result, success
from llmpod.apps.webserver.schemas.dashboard.tenant import TenantScreenOut
from llmpod.db import get_db
from llmpod.permission.permissions import TENANT_DASHBOARD_READ
from llmpod.apps.webserver.services.dashboard import tenant_dashboard_service as svc

router = APIRouter()


@router.get("/screen", response_model=Result[TenantScreenOut], summary="租户控制台整屏聚合（单请求）")
async def tenant_dashboard_screen(
    _perm: None = Depends(require_permission(TENANT_DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    tenant_id: int = Depends(current_tenant_id),
    from_: Annotated[
        datetime | None, Query(alias="from", description="起始时间 ISO8601；缺省今日 00:00（本地）")
    ] = None,
    to: Annotated[datetime | None, Query(description="结束时间 ISO8601；缺省当前时间")] = None,
):
    """统计卡（窗口内，本租户）+ 近 7 日趋势 + 可用模型 + 最近调用 + 余额/月消费。"""
    data = await svc.tenant_screen(db, tenant_id, from_=from_, to=to)
    return success(TenantScreenOut(**data))
