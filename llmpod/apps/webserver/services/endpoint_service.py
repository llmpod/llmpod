"""来源端点管理 service（外部 API 登记 / 维护）。

外部端点 = ModelEndpoint(deployment_id=NULL, engine_type="external")，经路由成员挂到
对外服务。删除时先解绑 RouteBinding 成员（逻辑外键无级联）。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.core.exceptions import Conflict, NotFound
from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
from llmpod.models import ModelEndpoint, RouteBinding


async def create_endpoint(
    db: AsyncSession,
    *,
    protocol: str,
    api_base: str,
    served_model: str,
    name: str,
    api_key: str | None = None,
    provider_name: str | None = None,
    path: str | None = None,
    operations: list | None = None,
) -> ModelEndpoint:
    """登记外部端点（deployment_id=NULL，来源=external）。"""
    endpoint = ModelEndpoint(
        deployment_id=None,
        engine_type="external",
        protocol=protocol,
        api_base=api_base,
        path=path,
        api_key=api_key,
        served_model=served_model,
        name=name,
        provider_name=provider_name,
        operations=operations or [],
        capabilities=[],
        enabled=True,
        health_status="healthy",
    )
    db.add(endpoint)
    await db.flush()
    return endpoint


async def list_endpoints(db: AsyncSession) -> list[ModelEndpoint]:
    return list((await db.execute(select(ModelEndpoint).order_by(ModelEndpoint.id.desc()))).scalars())


async def find_external_endpoints_by_models(
    db: AsyncSession,
    *,
    api_base: str,
    protocol: str,
    served_models: list[str],
) -> list[ModelEndpoint]:
    """按 (api_base, protocol, served_model) 查已登记的外部端点（登记的防重查）。

    ``path`` 不参与同一性：它是 chat 主路径，不影响「同一上游的同一模型」这一定义；
    ``api_base`` 按入参原样字符串比较（尾斜杠等写法差异视为不同地址，调用方口径
    同此）。以 ``engine_type="external"`` 限定而非 ``deployment_id IS NULL``：语义
    等价（外部登记恒写 external），等值条件也免去 IS NULL 在各测试桩上的解析差异。
    """
    rows = await db.execute(
        select(ModelEndpoint).where(
            ModelEndpoint.engine_type == "external",
            ModelEndpoint.api_base == api_base,
            ModelEndpoint.protocol == protocol,
            ModelEndpoint.served_model.in_(served_models),
        )
    )
    return list(rows.scalars())


async def get_endpoint(db: AsyncSession, endpoint_id: int) -> ModelEndpoint:
    endpoint = await db.get(ModelEndpoint, endpoint_id)
    if endpoint is None:
        raise NotFound(f"端点不存在: id={endpoint_id}")
    return endpoint


async def check_voice_bindings(db: AsyncSession, endpoint: ModelEndpoint, new_base: str | None = None) -> None:
    """外部音色只能通过原端点清理，换址或删除前必须先清空音色。"""
    if endpoint.deployment_id is not None or new_base == endpoint.api_base:
        return
    linked = select(VoiceMapping.id).where(VoiceMapping.endpoint_id == endpoint.id).limit(1)
    if (await db.execute(linked)).scalar() is not None:
        raise Conflict("该外部端点仍有注册音色，请先删除音色再更换地址或删除端点")


async def _endpoint_for_address_change(
    db: AsyncSession, endpoint_id: int, new_base: str | None = None
) -> ModelEndpoint:
    """外部音色只能通过原端点清理。换址或删除前与注册的共享锁互斥。"""
    stmt = (
        select(ModelEndpoint)
        .where(ModelEndpoint.id == endpoint_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    endpoint = (await db.execute(stmt)).scalar_one_or_none()
    if endpoint is None:
        raise NotFound(f"端点不存在: id={endpoint_id}")
    await check_voice_bindings(db, endpoint, new_base)
    return endpoint


async def update_endpoint(
    db: AsyncSession,
    *,
    endpoint_id: int,
    api_base: str | None = None,
    api_key: str | None = None,
    served_model: str | None = None,
    name: str | None = None,
    provider_name: str | None = None,
    path: str | None = None,
    operations: list | None = None,
    enabled: bool | None = None,
    health_status: str | None = None,
) -> ModelEndpoint:
    """维护端点；None=不改。"""
    if api_base is not None:
        endpoint = await _endpoint_for_address_change(db, endpoint_id, api_base)
        endpoint.api_base = api_base
    else:
        endpoint = await get_endpoint(db, endpoint_id)
    if api_key is not None:
        endpoint.api_key = api_key
    if served_model is not None:
        endpoint.served_model = served_model
    if name is not None:
        endpoint.name = name
    if provider_name is not None:
        endpoint.provider_name = provider_name
    if path is not None:
        endpoint.path = path
    if operations is not None:
        endpoint.operations = operations
    if enabled is not None:
        endpoint.enabled = enabled
    if health_status is not None:
        endpoint.health_status = health_status
    await db.flush()
    return endpoint


async def delete_endpoint(db: AsyncSession, *, endpoint_id: int) -> None:
    """删除端点；仍被 RouteBinding 引用时先解绑成员（悬空绑定会让路由快照残留死条目）。

    端点不存在 → NotFound 404（与 models/clusters 删除同语义；幂等成功会让
    「打错 id 也返回 200」无从与真实删除区分）。
    """
    endpoint = await _endpoint_for_address_change(db, endpoint_id)
    bindings = list((await db.execute(select(RouteBinding).where(RouteBinding.endpoint_id == endpoint_id))).scalars())
    for b in bindings:
        await db.delete(b)
    await db.delete(endpoint)
    await db.flush()
