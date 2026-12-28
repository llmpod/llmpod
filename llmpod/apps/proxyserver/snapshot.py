"""配置快照：PG 配置态 → API 网关内存路由表。

快照为不可变对象，由后台轮询任务重建后原子替换（热更新不中断，默认 3s 周期）。
轮询有周期，新增路由/新绑成员要等到下一轮才进快照，网关因此保留一条回源点查的
旁路（``load_route_entry``）——两条路径共用 ``build_route_entry`` 的装配规则。
装配规则：
- 路由全集进快照（unpublished 也在——路由层据此返回 403（model_not_published），
  与「路由不存在」的 404 区分开，不把「下架」与「不存在」混同）；
- 每个路由的候选来源 = RouteBinding（enabled）+ ModelEndpoint（enabled + healthy）展开；
- RouteTarget 带 protocol/operations/api_key：转发按协议族筛选候选、api_key 设
  header（请求阶段仅读快照；operations 为端点声明，不参与运行时候选过滤）；
- 维护态随快照下发（全局设置的 maintenance 字段），管道据此拦租户 Key——
  复用既有轮询周期热更新，不新增轮询任务。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.models import ModelEndpoint, Route, RouteBinding, Tenant, TenantModelBlock
from llmpod.models.route import FAILOVER_ENABLED_DEFAULT, FAILOVER_MAX_RETRIES_DEFAULT
from llmpod.services.publish_service import get_route_by_name, list_bindings
from llmpod.services.settings_service import MaintenanceState, get_maintenance, get_settings
from llmpod.tunnel.schemas.engine import engine_health_path


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EngineTarget:
    node_id: str
    instance_id: str
    mode: str
    base: str
    health_path: str


async def engine_targets(db, endpoints) -> dict[int, EngineTarget]:
    """Batch-resolve the head shard of each serving replica, for both snapshot paths."""
    from llmpod.models.instance import Instance
    from llmpod.models.model_deployment_instance import ModelDeploymentInstance as Engine
    from llmpod.models.node import Node

    local = [e for e in endpoints if e.deployment_id is not None]
    replicas = {e.model_deployment_replica_id for e in local if e.model_deployment_replica_id}
    heads = {}
    if replicas:
        rows = await db.execute(
            select(Engine.replica_id, Instance.deployment_id, Instance.instance_id, Node.id, Node.network_mode)
            .join_from(Engine, Instance, Instance.model_deployment_instance_id == Engine.instance_id)
            .join(Node, Node.id == Instance.assigned_node)
            .where(
                Engine.replica_id.in_(replicas),
                Engine.role.in_(("full", "decode")),
                Instance.spec["node_rank"].as_integer() == 0,
            )
        )
        for replica, deployment, instance, node, mode in rows:
            key = (replica, deployment)
            heads[key] = None if key in heads else (node, instance, mode)

    # 四层拓扑引入前，端点直接记录 rank-0 实例。仅保留可确认归属的旧直连地址。
    legacy = {}
    legacy_ids = {e.instance_id for e in local if not e.model_deployment_replica_id and e.instance_id}
    if legacy_ids:
        rows = await db.execute(
            select(Instance.instance_id, Instance.deployment_id, Instance.assigned_node)
            .join(Node, Node.id == Instance.assigned_node)
            .where(
                Instance.instance_id.in_(legacy_ids),
                Instance.model_deployment_instance_id.is_(None),
                Instance.rank == 0,
                Node.network_mode == "direct",
            )
        )
        for instance, deployment, node in rows:
            legacy[instance, deployment] = (node, instance, "direct")

    result = {}
    for e in local:
        if e.model_deployment_replica_id:
            head = heads.get((e.model_deployment_replica_id, e.deployment_id))
        else:
            head = legacy.get((e.instance_id, e.deployment_id))
        if head:
            result[e.id] = EngineTarget(*head, e.api_base, engine_health_path(e.engine_type))
    return result


@dataclass(frozen=True)
class RouteTarget:
    """一个可选的来源端点（经路由成员展开后的可调用目标）。"""

    endpoint_id: int
    deployment_id: str | None
    api_base: str
    path: str | None
    served_model: str
    engine_type: str
    weight: int
    priority: int
    protocol: str = "openai"
    api_key: str | None = None
    # 端点声明的操作（本地部署按引擎能力投影、外部端点用于管理端探测）；不参与网关运行时候选过滤。
    operations: tuple[str, ...] = ()
    # 上游展示名（快照自端点 ``name``：本地端点是部署名、外部端点是登记名，恒非空）。
    # 字段名沿用 provider_name 只为对齐 request_log 列名与前端 JSON 契约，语义已不是
    # 「供应商」——原来取自可空的 ModelEndpoint.provider_name，空值会让上游认不出来。
    # 快照装配恒显式传值；缺省 None 仅兜底 wire/测试构造（同 RouteEntry 的 failover 缺省口径）
    provider_name: str | None = None
    engine: EngineTarget | None = None

    @property
    def upstream_type(self) -> str:
        """上游流向：deployment_id 有值=本地部署，NULL=外部登记端点。"""
        return "local" if self.deployment_id else "external"


@dataclass(frozen=True)
class RouteEntry:
    """路由条目：对外名 → 定价 + failover 配置 + 可选端点集。"""

    route_id: int
    name: str
    status: str
    input_price_per_mtok: Decimal | None
    output_price_per_mtok: Decimal | None
    cached_input_price_per_mtok: Decimal | None = None
    # STT 按秒价（transcriptions/translations 计费用；None=不计费）
    stt_price_per_second: Decimal | None = None
    # 文生图档表（generations/edits 按张 × 尺寸档计费用；None/空=不计费）
    image_tiers: list | None = None
    # 与 Route 列默认同源（列非空，快照装配恒显式传值；缺省仅兜底 wire 构造）
    failover_enabled: bool = FAILOVER_ENABLED_DEFAULT
    failover_max_retries: int = FAILOVER_MAX_RETRIES_DEFAULT
    targets: tuple[RouteTarget, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ConfigSnapshot:
    """网关配置快照（鉴权/路由所需的全部配置态）。"""

    version: int
    routes: dict[str, RouteEntry]
    # 租户域授权态：tenant_id → 生效封禁路由 ID 集 / tenant_id → Tenant.status。
    # 热路径授权（authz）从这里取，免每请求两次 PG 点查；变更经周期轮询生效
    tenant_blocked_routes: dict[int, set[int]] = field(default_factory=dict)
    tenant_statuses: dict[int, str] = field(default_factory=dict)
    maintenance: MaintenanceState = field(default_factory=MaintenanceState)
    # 「记录请求体」开关（全局设置 bodySnapshot，默认关）：维护态同款载体——
    # 随快照下发复用 3s 轮询周期热更新，落账路径读内存即可，不另设轮询/缓存
    body_snapshot: bool = False
    # body 块轮转的管理端覆盖值（全局设置；None = 未配置，回落 env 缺省）。
    # sweep 循环每轮据此重建策略（见 background.register_background_tasks），
    # 管理端改轮转方式/数值与开关同周期热生效
    body_retention_mode: str | None = None
    body_retention_days: int | None = None
    body_max_bytes: int | None = None
    # 只保留本轮应接流量却找不到唯一主实例的端点，用于下一轮对比。
    unresolved_endpoints: frozenset[int] = frozenset()

    def get(self, name: str) -> RouteEntry | None:
        return self.routes.get(name)


async def _load_all(db: AsyncSession, entity) -> list:
    return list((await db.execute(select(entity))).scalars())


def _candidate(binding: RouteBinding, endpoints: dict[int, ModelEndpoint]) -> ModelEndpoint | None:
    endpoint = endpoints.get(binding.endpoint_id)
    if not binding.enabled or endpoint is None or not endpoint.enabled or endpoint.health_status != "healthy":
        return None
    return endpoint


async def _route_engines(
    db: AsyncSession,
    bindings_by_route: dict[int, list[RouteBinding]],
    endpoints: dict[int, ModelEndpoint],
) -> tuple[dict[int, EngineTarget], frozenset[int]]:
    """只解析能参与转发的本地端点，同一端点绑定多个路由时只解析一次。"""
    local: dict[int, ModelEndpoint] = {}
    for bindings in bindings_by_route.values():
        for binding in bindings:
            endpoint = _candidate(binding, endpoints)
            if endpoint is not None and endpoint.deployment_id is not None:
                local[endpoint.id] = endpoint
    engines = await engine_targets(db, local.values()) if local else {}
    return engines, frozenset(local.keys() - engines.keys())


def build_route_entry(
    route: Route,
    bindings: list[RouteBinding],
    endpoints_by_id: dict[int, ModelEndpoint],
    engines: dict[int, EngineTarget],
) -> RouteEntry:
    """单条路由装配：成员逐条展开为候选端点。

    全量构建与回源点查共用本函数——候选过滤口径（成员 enabled → 端点
    enabled 且 healthy）只此一处，两条路径装配出的条目才能一致。
    """
    targets: list[RouteTarget] = []
    for b in bindings:
        e = _candidate(b, endpoints_by_id)
        if e is None:
            continue
        engine = engines.get(e.id)
        if e.deployment_id is not None and engine is None:
            continue
        targets.append(
            RouteTarget(
                endpoint_id=e.id,
                deployment_id=e.deployment_id,
                api_base=e.api_base,
                path=e.path,
                served_model=e.served_model,
                engine_type=e.engine_type,
                weight=b.weight,
                priority=b.priority,
                protocol=e.protocol,
                api_key=e.api_key,
                operations=tuple(e.operations or []),
                provider_name=e.name,
                engine=engine,
            )
        )
    return RouteEntry(
        route_id=route.id,
        name=route.name,
        status=route.status,
        input_price_per_mtok=route.input_price_per_mtok,
        output_price_per_mtok=route.output_price_per_mtok,
        cached_input_price_per_mtok=route.cached_input_price_per_mtok,
        stt_price_per_second=route.stt_price_per_second,
        image_tiers=route.image_tiers,
        failover_enabled=route.failover_enabled,
        failover_max_retries=route.failover_max_retries,
        targets=tuple(targets),
    )


async def build_config_snapshot(
    db: AsyncSession, *, version: int = 0, previously_unresolved: frozenset[int] = frozenset()
) -> ConfigSnapshot:
    """全量读配置态并装配快照（单机规模配置态，全量拉取 + Python 装配）。"""
    routes = await _load_all(db, Route)
    bindings = await _load_all(db, RouteBinding)
    endpoints = await _load_all(db, ModelEndpoint)
    tenants = await _load_all(db, Tenant)
    blocks = await _load_all(db, TenantModelBlock)
    maintenance = await get_maintenance(db)
    settings = await get_settings(db)

    bindings_by_route: dict[int, list[RouteBinding]] = {r.id: [] for r in routes if r.status == "published"}
    for b in bindings:
        if b.route_id in bindings_by_route:
            bindings_by_route[b.route_id].append(b)

    ep_by_id = {e.id: e for e in endpoints}
    engines, unresolved = await _route_engines(db, bindings_by_route, ep_by_id)
    # 全量快照负责告警。单条回源不重复报警，停用、解绑也不误报为恢复。
    for endpoint_id in sorted(unresolved - previously_unresolved):
        e = ep_by_id[endpoint_id]
        log.warning(
            "无法确定服务实例，暂停端点 endpoint=%s deployment=%s replica=%s",
            e.id,
            e.deployment_id,
            e.model_deployment_replica_id,
        )
    for endpoint_id in sorted(previously_unresolved.intersection(engines)):
        log.info("服务实例已恢复 endpoint=%s", endpoint_id)

    entries: dict[str, RouteEntry] = {}
    for route in routes:
        entries[route.name] = build_route_entry(route, bindings_by_route.get(route.id, []), ep_by_id, engines)

    # 租户域授权态：active 封禁集 + 租户状态（authz 热路径消费，随轮询热更新）
    tenant_blocked_routes: dict[int, set[int]] = {}
    for block in blocks:
        if block.status == "active":
            tenant_blocked_routes.setdefault(block.tenant_id, set()).add(block.route_id)
    tenant_statuses = {t.id: t.status for t in tenants}

    return ConfigSnapshot(
        version=version,
        routes=entries,
        unresolved_endpoints=unresolved,
        tenant_blocked_routes=tenant_blocked_routes,
        tenant_statuses=tenant_statuses,
        maintenance=maintenance,
        body_snapshot=settings.bodySnapshot,
        body_retention_mode=settings.bodyRetentionMode,
        body_retention_days=settings.bodyRetentionDays,
        body_max_bytes=settings.bodyMaxBytes,
    )


async def load_route_entry(db: AsyncSession, name: str) -> RouteEntry | None:
    """按对外名回源装配单条路由（点查，不整表扫）；库中无此名返回 None。

    网关用它补查快照还没轮到的名字：新增路由、路由刚绑上成员都不必等下一个
    轮询周期即可生效。只补「快照没有」这一侧——快照已有的结论不被覆盖，下架与
    删除的滞后由周期轮询承担（重建时回源缓存一并作废，不被 TTL 拖尾）。
    """
    route = await get_route_by_name(db, name)
    if route is None:
        return None
    if route.status != "published":
        return build_route_entry(route, [], {}, {})

    bindings = await list_bindings(db, route_id=route.id)
    endpoints_by_id: dict[int, ModelEndpoint] = {}
    if bindings:
        endpoint_ids = [b.endpoint_id for b in bindings]
        endpoints = list((await db.execute(select(ModelEndpoint).where(ModelEndpoint.id.in_(endpoint_ids)))).scalars())
        endpoints_by_id = {e.id: e for e in endpoints}
    engines, _ = await _route_engines(db, {route.id: bindings}, endpoints_by_id)
    return build_route_entry(route, bindings, endpoints_by_id, engines)
