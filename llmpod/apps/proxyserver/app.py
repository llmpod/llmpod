"""ProxyServer API 网关应用。

进程形态：独立进程（python -m llmpod proxyserver，:8090）。
本文件只做装配：lifespan（DB/Redis/记账/计费接线 + 后台轮询）+ 挂载路由
（routes/，runtime 挂 app.state.proxy）；请求生命周期编排见 inference_handler.py。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.proxyserver.data_tunnel import DataTunnels
from llmpod.apps.proxyserver.billing import BillingService, reset_frozen_state
from llmpod.apps.proxyserver.routes import router as inference_router
from llmpod.apps.proxyserver.routes.inference import chat_completions
from llmpod.apps.proxyserver.routing import EndpointAffinity, EndpointSelector
from llmpod.apps.proxyserver.snapshot import ConfigSnapshot, RouteEntry, build_config_snapshot, load_route_entry
from llmpod.config.enums import AffinityFailoverPolicy
from llmpod.config.settings import Settings, settings
from llmpod.utils.taskwatch import BackgroundTaskManager
from llmpod.services.settings_service import clear_settings_cache

# 转发客户端工厂在此 re-export：集成测试经 app 模块命名空间 monkeypatch，
# 且路由模块从 protocol 包直接 import（绑定各自引用，互不影响）。
from llmpod.apps.proxyserver.protocol import (  # noqa: F401  re-export 供测试 patch
    get_anthropic_client,
    get_openai_client,
    get_rerank_http_client,
)
from llmpod.apps.proxyserver.background import register_background_tasks

log = logging.getLogger("llmpod.proxyserver")

# 回源结论缓存：快照未覆盖的名字在 TTL 内不再回源。快照答得出的永远走快路径，答不出
# 的那一侧（刚发布、刚绑成员，以及查无此名）才是每次请求都要打库的地方。TTL 只挡回源
# 流量：快照重建（周期轮询）时会整体作废本缓存，删除类变更不被 TTL 拖尾。
_RESOLVE_CACHE_TTL_SECONDS = 5.0
_RESOLVE_CACHE_MAX = 1024


# quota 重建 marker：存在即认为 Redis 计数器是上次写入的存活态，跳过全表重建。
# 带 TTL 兜底：计数器若因清库/驱逐丢失而 marker 仍存活，TTL 到期后下一次重启会重新
# 重建（重建本身就高不回填，见 limits.rebuild_quota_counters），避免配额被「used=0」
# 无限放行。
_QUOTA_REBUILD_MARKER = "llmpod:quota:rebuild"
_QUOTA_REBUILD_MARKER_TTL = 7 * 24 * 3600  # 7 天：计数器本应常驻，TTL 仅兜底，不频繁重建


@dataclass
class _ResolvedRoute:
    """一次回源的结论及其有效期；entry=None 表示库中查无此名。"""

    expires_at: float
    entry: RouteEntry | None


class ProxyRuntime:
    """网关运行态：配置快照（原子替换）+ 快照外的回源 + 端点选择器 + 后台任务登记。"""

    def __init__(self, cfg=settings) -> None:
        self.cfg = cfg
        self.tunnels = DataTunnels(cfg)
        self._snapshot: ConfigSnapshot | None = None
        if cfg.affinity_enabled and cfg.affinity_failover_policy not in AffinityFailoverPolicy.values():
            # 策略取值写错只告警不拦启动：请求路径按非 strict 处理（rebind 语义），
            # 行为退到可用性优先那一侧
            log.warning(
                "未知的亲和换端策略 %r（合法取值 %s），按 rebind（可用性优先）处理",
                cfg.affinity_failover_policy,
                AffinityFailoverPolicy.values(),
            )
        self.selector = EndpointSelector(
            reachable=self.tunnels.available,
            validation=self.tunnels.validation_token,
            capacity=cfg.upstream_max_connections,
            cooldown_seconds=cfg.upstream_cooldown_seconds,
            failure_threshold=cfg.upstream_failure_threshold,
            affinity=(
                EndpointAffinity(
                    ttl_seconds=cfg.affinity_ttl_seconds,
                    max_entries=cfg.affinity_max_entries,
                    stride=cfg.affinity_stride,
                )
                if cfg.affinity_enabled
                else None
            ),
        )
        # fire-and-forget 记账任务的强引用集合（防 GC 中断落账）
        self.log_tasks: set[asyncio.Task] = set()
        # 在途请求 id 集（hold reaper 的跳过集）：本进程仍在处理的请求，其 hold 即便
        # 超 TTL 也不回收（长流场景）；请求结束/流收尾时解除登记
        self.active_request_ids: set[str] = set()
        # 回源结论缓存：name → _ResolvedRoute
        self._resolved: dict[str, _ResolvedRoute] = {}

    @property
    def snapshot(self) -> ConfigSnapshot:
        if self._snapshot is None:
            raise RuntimeError("config snapshot not loaded yet")
        return self._snapshot

    async def rebuild(self, db: AsyncSession) -> ConfigSnapshot:
        # 重建 = 现在生效：清全局设置的进程 TTL 缓存（否则维护开关要再等一个 TTL 才
        # 拦得住），并作废回源旁路的旧结论（否则已删路由还能被缓存顶回来一个 TTL）
        clear_settings_cache()
        previous = self._snapshot.unresolved_endpoints if self._snapshot is not None else frozenset()
        snap = await build_config_snapshot(db, previously_unresolved=previous)
        self.tunnels.update(snap.routes.values(), replace=True)
        self._snapshot = snap  # 引用替换即原子切换（frozen dataclass）
        self._resolved.clear()
        return snap

    async def get_or_build(self, db: AsyncSession) -> ConfigSnapshot:
        if self._snapshot is None:
            await self.rebuild(db)
        return self._snapshot

    async def resolve(self, db: AsyncSession, name: str) -> RouteEntry | None:
        """按对外名取路由条目：快照命中直接用，未覆盖时才回源点查（结论短期缓存）。

        回源只补「快照还没轮到」——新增路由、路由刚绑上成员，发布后立即可用，
        不必等下一个轮询周期；快照已有的结论不被覆盖，下架与删除的滞后由周期
        重建承担（重建时作废回源缓存，不被 TTL 拖尾）。
        """
        snapshot = await self.get_or_build(db)
        entry = snapshot.get(name)
        if entry is not None and entry.targets:
            return entry

        cached = self._resolved.get(name)
        if cached is not None and cached.expires_at > time.monotonic():
            if cached.entry is not None:
                return cached.entry
            return entry  # 缓存结论是「查无此名」→ 回落快照口径

        loaded = await load_route_entry(db, name)
        self._remember_resolved(name, loaded)
        if loaded is not None:
            self.tunnels.update([loaded])
            return loaded
        return entry  # 回源也答不出：保留快照那条（存在但无候选），删除滞后交给轮询

    def _remember_resolved(self, name: str, entry: RouteEntry | None) -> None:
        # 表满整体清空：有界优先于命中率，本缓存只挡回源流量，重建成本为零
        if len(self._resolved) >= _RESOLVE_CACHE_MAX:
            self._resolved.clear()
        expires_at = time.monotonic() + _RESOLVE_CACHE_TTL_SECONDS
        self._resolved[name] = _ResolvedRoute(expires_at=expires_at, entry=entry)

    # 异步记账：logger 为 None = 不记账（测试默认/显式关闭）；log_db 为测试注入
    logger = None
    log_db = None
    # 钱包扣费：billing 为 None = 不扣费（测试默认；生产在 lifespan 接线）
    billing = None


class UnhandledErrorMiddleware:
    """未捕获异常兜底（纯 ASGI 中间件）。

    正常出口（含所有领域拒绝）都在各 handler 内盖了请求 ID，只有打穿到这里的
    意外异常原先由服务器默认行为回一行纯文本 500、无任何可报障的号。这里回
    结构化错误体 + 新生成的请求 ID（该号不对应计量行——意外异常的请求没有
    走到落账，只能配合本中间件的 traceback 日志排查），并吞掉异常（traceback
    由这里记，不再向服务器重抛）。

    响应已开始（流式中途崩溃）时无法再回错误体：记日志后原样重抛交服务器断连。
    头名按路径判协议族：/v1/messages 族带 anthropic 惯例的 request-id，
    其余只带 openai 惯例的 x-request-id。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def _send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except Exception as exc:
            path = scope.get("path", "")
            log.exception("unhandled exception in proxyserver (path=%s): %r", path, exc)
            if response_started:
                raise
            request_id = uuid.uuid4().hex
            response = JSONResponse(
                status_code=500,
                content={
                    "error": {
                        "message": "gateway internal error (quote this request id when reporting)",
                        "type": "server_error",
                        "code": "internal_error",
                        "request_id": request_id,
                    }
                },
            )
            response.headers["x-request-id"] = request_id
            if path.startswith("/v1/messages"):
                response.headers["request-id"] = request_id
            try:
                await response(scope, receive, send)
            except Exception:
                # 发送失败 = 响应实际已开始（流式中途崩溃的竞态窗口：start 标志
                # 在任务组交错下可能未及置位）。回落为重抛原异常——响应无法回收，
                # 交服务器断连，与未装本中间件时的行为一致
                raise exc


def create_proxy_app(cfg: Settings | None = None) -> FastAPI:
    cfg = cfg or settings
    runtime = ProxyRuntime(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from llmpod.db import init_required_dbs, close_all_dbs

        await init_required_dbs(cfg)
        background_tasks = BackgroundTaskManager()
        try:
            from pathlib import Path

            from llmpod.apps.proxyserver.bodystore import LocalFileBodyStore
            from llmpod.apps.proxyserver.limits import rebuild_quota_counters
            from llmpod.apps.proxyserver.request_logger import RequestLogger
            from llmpod.db import get_db_context
            from llmpod.services.api_key_service import warm_apikey_cache

            async with get_db_context() as db:
                redis = await app_dependency_redis()
                await warm_apikey_cache(db, redis)
                await runtime.rebuild(db)
                # 有未结账时保留冻结并告警；只有干净状态才做零值归一。
                await reset_frozen_state(db)
                # Redis 配额计数器丢失（清库/持久化关闭重启）才从 PG 调用日志聚合重建；
                # marker 在则跳过全表扫——常规重启开销 O(1)
                try:
                    marker = await redis.get(_QUOTA_REBUILD_MARKER)
                    if marker is None:
                        counts = await rebuild_quota_counters(db, redis)
                        await redis.set(_QUOTA_REBUILD_MARKER, "1", ex=_QUOTA_REBUILD_MARKER_TTL)
                        if counts["keys"]:
                            log.info("quota counters rebuilt from request_log: %s", counts)
                except Exception:
                    log.exception("quota counter rebuild failed (startup)")
            body_store = LocalFileBodyStore(Path(cfg.body_dir))

            def _snapshot_switch() -> bool:
                """管理端「记录请求体」开关（系统设置，默认关）。随配置快照下发
                （3s 轮询重建），读内存快照即可——与维护态同一载体，无独立缓存。"""
                return runtime.snapshot.body_snapshot

            runtime.logger = RequestLogger(
                db_factory=get_db_context, store=body_store, snapshot_enabled=_snapshot_switch
            )
            # 钱包扣费接线（PG 独占记账，短事务）
            runtime.billing = BillingService(db_factory=get_db_context, write_concurrency=cfg.pg_pool_size)
            # 定时任务（config 热更新 / BodyStore 轮转 / 悬空冻结回收）集中登记
            # 在 background.py，任务清单见 register_background_tasks
            register_background_tasks(
                background_tasks, runtime=runtime, cfg=cfg, body_store=body_store, db_context=get_db_context
            )
            if cfg.proxy_gc_threshold:
                # 在接流量前完成启动对象的全代扫描，避免首轮并发建连时集中回收。
                import gc

                gc.collect()
            background_tasks.start(runtime.tunnels.run, name="engine-probes")
            yield
        finally:
            await background_tasks.stop()
            # 请求记账任务有自己的完成策略：限时等待，再取消仍未完成的任务。
            if runtime.log_tasks:
                _, pending = await asyncio.wait(runtime.log_tasks, timeout=10)
                for pending_task in pending:
                    pending_task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            from llmpod.apps.proxyserver.limits import drain_usage_writes
            from llmpod.apps.proxyserver.protocol import close_shared_clients

            try:
                async with asyncio.timeout(10):
                    await drain_usage_writes()
            except TimeoutError:
                log.error("Timed out draining Redis usage writes")
            await close_shared_clients()
            await close_all_dbs()

    async def app_dependency_redis():
        from llmpod.db import get_redis as _gr

        return _gr()

    app = FastAPI(
        title="LLMPod ProxyServer",
        lifespan=lifespan,
        # 文档端点与管理端同闸（docs_enabled，默认关）：API 网关 schema 对外暴露
        # 只服务调试，生产无理由放开
        docs_url="/docs" if cfg.docs_enabled else None,
        redoc_url="/redoc" if cfg.docs_enabled else None,
        openapi_url="/openapi.json" if cfg.docs_enabled else None,
    )
    app.state.proxy = runtime
    app.add_api_websocket_route("/ws/tunnel", runtime.tunnels.serve)
    # Chat 占推理流量的大头。直接注册到主路由，保留 FastAPI 的依赖、
    # 覆盖和 OpenAPI 契约，省去每次匹配嵌套路由的开销。
    app.post("/v1/chat/completions")(chat_completions)
    app.include_router(inference_router)
    # 兜底中间件先 add = 内层（贴路由），CORS 后 add = 外层——未捕获异常的
    # 兜底 500 也要经过 CORS 加跨源头，浏览器端才能读到错误体。
    # CORS 与 webserver 共用配置（LLMPOD_CORS_ORIGINS，默认 ["*"]）：SDK 服务端
    # 调用不依赖 CORS；租户端在线调试由浏览器直连网关端口（与管理端不同端口
    # 即跨源），默认放行保证该功能可用。
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=cfg.cors_origins != ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Audio-Truncated", "x-request-id"],
    )

    return app


# 全局应用实例（uvicorn: llmpod.apps.proxyserver.app:app）
app = create_proxy_app()
