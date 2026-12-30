"""管理员数据看板路由（大屏数据展示）。

历史曲线读 PG（5min 桶聚合），查询逻辑在 metric_query_service；本层只做参数
校验与 Result 包装。部署实时引擎指标读 scraper 内存快照（路由在
apps/webserver/routes/admin/deployment.py）。``/screen`` 为大屏单请求聚合
（dashboard_screen_service），一屏一次往返；``/realtime`` 同理走热层
（dashboard_realtime_service），``/scrape-health`` 暴露抓取链路自监控。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.webserver.auth.deps import require_permission
from llmpod.apps.webserver.metrics_scraper import get_scraper, touch_scraper_demand
from llmpod.apps.webserver.schemas import Result, success
from llmpod.apps.webserver.schemas.dashboard.engines import AnomalyOut, EngineHistoryOut
from llmpod.apps.webserver.schemas.dashboard.overview import (
    ModelStatOut,
    OverviewOut,
    ScreenOut,
    SummaryOut,
    TenantStatOut,
    TrendPointOut,
)
from llmpod.apps.webserver.schemas.dashboard.realtime import RealtimeOut, TokensOut
from llmpod.db import get_db
from llmpod.permission.permissions import DASHBOARD_READ
from llmpod.apps.webserver.services.dashboard import dashboard_anomaly_service as anomaly_svc
from llmpod.apps.webserver.services.dashboard import dashboard_overview_service as overview_svc
from llmpod.apps.webserver.services.dashboard import dashboard_realtime_service as realtime_svc
from llmpod.apps.webserver.services.dashboard import dashboard_screen_service as screen_svc
from llmpod.apps.webserver.services.dashboard import metric_query_service as svc
from llmpod.core.exceptions import LLMPodValidationError
from llmpod.apps.webserver.services.dashboard.metric_query_service import DASHBOARD_DIMS, DASHBOARD_MAX_SPAN_DAYS

router = APIRouter()

# /realtime 与 /tokens 的 dim 参数共用一个词表（service 层 DASHBOARD_DIMS 单源）
DimParam = Literal[DASHBOARD_DIMS]
# 大屏三个端点的区间参数（/realtime、/engines/history、/anomaly）。
# 区间语义与校验单源在 metric_query_service.resolve_dashboard_range：缺省今日零点
# → 当前，to 超当前钳位，反序/超跨度抛 LLMPodValidationError 转 422。本模块这三个
# 端点的聚合粒度由后端按跨度定（梯子见 dashboard_realtime_service 里带进去的界线），
# 调用方不传——注意 /model-deployments/{id}/stats 是另一个模块的端点，仍收 granularity。
_FROM_DESC = f"区间起点 ISO8601；缺省本地今日 00:00（跨度上限 {DASHBOARD_MAX_SPAN_DAYS} 天，超出 422）"
_TO_DESC = "区间终点 ISO8601；缺省当前，晚于当前按当前处理"


def _reject_removed_params(window: str | None, granularity: str | None = None) -> None:
    """旧的 ``window`` / ``granularity`` 参数显式拒掉，不静默忽略。

    两者已随区间化下线。FastAPI 对未声明的查询参数是静默丢弃的，于是没跟上的
    调用方（发 `window=1h`）会拿到 200 + 今日全量数据，KPI 环比还全是 null，
    但页面上看不出任何异常——正是「拼错参数要能从 422 里发现」要避免的形态。
    保留形参只为把这份静默变成一次可见的失败。
    """
    if window is not None or granularity is not None:
        raise LLMPodValidationError("window 和 granularity 已停用，请改用 from 和 to 指定时间范围")


def _from_or_default(from_: datetime | None) -> datetime:
    # 不给 from 不等于「全历史」：这些聚合端点按 90 天上限把缺省锚到当前往回推，
    # 与 /realtime 系（缺省今日零点）口径不同但同受跨度护栏约束
    return from_ or datetime.now(timezone.utc) - timedelta(days=DASHBOARD_MAX_SPAN_DAYS)


def _to_or_default(to: datetime | None) -> datetime:
    return to or datetime.now(timezone.utc)


@router.get("/summary", response_model=Result[SummaryOut], summary="数据看板顶部摘要卡")
async def dashboard_summary(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[datetime | None, Query(alias="from", description="起始时间 ISO8601")] = None,
    to: Annotated[datetime | None, Query(description="结束时间 ISO8601")] = None,
):
    """窗口内调用数/活跃模型/平均 TTFT/错误率/Token + 节点在线态。"""
    data = await svc.summary(
        db,
        from_=_from_or_default(from_),
        to=_to_or_default(to),
    )
    return success(SummaryOut(**data))


@router.get("/screen", response_model=Result[ScreenOut], summary="总览大屏整屏聚合（单请求）")
async def dashboard_screen(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[
        datetime | None, Query(alias="from", description="起始时间 ISO8601；缺省今日 00:00（本地）")
    ] = None,
    to: Annotated[datetime | None, Query(description="结束时间 ISO8601；缺省当前时间")] = None,
):
    """统计卡（窗口内）+ 集群 GPU 池 / 部署概览 / 事件流（实时或近窗），一次返回整屏。"""
    data = await screen_svc.screen(db, from_=from_, to=to)
    return success(ScreenOut(**data))


@router.get("/trend", response_model=Result[list[TrendPointOut]], summary="调用趋势（近 N 天）")
async def dashboard_trend(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    days: Annotated[int, Query(ge=1, le=90)] = 14,
):
    """近 N 天逐日调用量 + 错误率（空日补 0）。"""
    points = await svc.trend(db, days=days)
    return success([TrendPointOut(**p) for p in points])


@router.get("/models", response_model=Result[list[ModelStatOut]], summary="模型统计表")
async def dashboard_models(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
    top_n: Annotated[int, Query(ge=1, le=50)] = 10,
    model: Annotated[str | None, Query(description="按模型别名过滤（下推 SQL）")] = None,
    tenant_id: Annotated[int | None, Query(description="按租户过滤（下推 SQL）")] = None,
):
    """按调用量排序的模型 top N（含占比/平均 TTFT/错误率/Token；可选模型/租户筛选）。"""
    items = await svc.model_ranking(
        db,
        from_=_from_or_default(from_),
        to=_to_or_default(to),
        top_n=top_n,
        model=model,
        tenant_id=tenant_id,
    )
    return success([ModelStatOut(**i) for i in items])


@router.get("/tenants", response_model=Result[list[TenantStatOut]], summary="租户统计表")
async def dashboard_tenants(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
    top_n: Annotated[int, Query(ge=1, le=50)] = 10,
):
    """按调用量排序的租户 top N（含租户名；平台 Key 不计入）。"""
    items = await svc.tenant_ranking(
        db,
        from_=_from_or_default(from_),
        to=_to_or_default(to),
        top_n=top_n,
    )
    return success([TenantStatOut(**i) for i in items])


# ---- 实时大屏（/realtime）与 Token 汇总（/tokens）----


@router.get("/realtime", response_model=Result[RealtimeOut], summary="实时大屏整屏（热层）")
async def dashboard_realtime(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[datetime | None, Query(alias="from", description=_FROM_DESC)] = None,
    to: Annotated[datetime | None, Query(description=_TO_DESC)] = None,
    prev_from: Annotated[
        datetime | None, Query(description="环比对照窗起点；与 prev_to 同给同缺、必须等长且紧邻当前区间")
    ] = None,
    prev_to: Annotated[datetime | None, Query(description="环比对照窗终点；缺省则各 delta_* 为 null")] = None,
    window: Annotated[str | None, Query(description="已下线，改用 from/to", deprecated=True)] = None,
    granularity: Annotated[str | None, Query(description="已下线，粒度由跨度决定", deprecated=True)] = None,
    dim: Annotated[
        DimParam, Query(description="构成维度：model | deployment | tenant | api_key（非法值 422）")
    ] = "model",
    model: Annotated[str | None, Query(description="按模型别名筛选整屏（空串视为未过滤）")] = None,
    tenant_id: Annotated[int | None, Query(description="按租户筛选整屏")] = None,
    api_key_id: Annotated[int | None, Query(description="按 API Key 筛选整屏")] = None,
):
    """实时整屏：跨度 ≤1h 且热层有覆盖时走 scraper 内存热层（粒度=抓取间隔），
    否则回落 5min 桶冷层；聚合粒度按跨度定（≤6h→5m、≤48h→1h、更长→1d）。

    KPI 环比对照窗由 ``prev_from`` / ``prev_to`` 给出：后端不再知道「今日」这类
    语义，无从推断该跟哪一段比。不给则各 ``delta_*`` 为 null。

    可选筛选 ``model`` / ``tenant_id`` / ``api_key_id`` 作用于所有 API 网关侧面板；
    引擎网格不受筛选影响，且带筛选时一律走冷层（``source=cold``、``in_flight``
    为 null）——语义与边界见 ``dashboard_realtime_service.RealtimeFilter``。

    一次返回 KPI + 趋势 + 构成 + 分布 + 引擎网格；构成整窗随响应返回，光标擦洗全在前端本地完成。
    """
    _reject_removed_params(window, granularity)
    # 消费即触碰：引擎抓取在需求窗口内升快档（前端无需传任何参数）
    touch_scraper_demand()
    data = await realtime_svc.realtime(
        db,
        from_=from_,
        to=to,
        prev_from=prev_from,
        prev_to=prev_to,
        dim=dim,
        model=model,
        tenant_id=tenant_id,
        api_key_id=api_key_id,
    )
    return success(RealtimeOut(**data))


@router.get("/tokens", response_model=Result[TokensOut], summary="Token 汇总表（维度切换）")
async def dashboard_tokens(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    dim: Annotated[DimParam, Query(description="汇总维度：model | deployment | tenant | api_key")] = "model",
    from_: Annotated[datetime | None, Query(alias="from", description="缺省今日 00:00（本地）")] = None,
    to: Annotated[datetime | None, Query(description="缺省当前时间")] = None,
    top: Annotated[int, Query(ge=1, le=50)] = 5,
    model: Annotated[str | None, Query(description="按模型别名过滤（维度列之外的列过滤）")] = None,
    tenant_id: Annotated[int | None, Query(description="按租户过滤（维度列之外的列过滤）")] = None,
):
    """按维度聚合的 Token 汇总（input/output/其中缓存/合计/占比 + 长尾折叠 + 合计行）。"""
    data = await svc.token_summary(db, dim=dim, from_=from_, to=to, top=top, model=model, tenant_id=tenant_id)
    return success(TokensOut(dim=dim, **data))


@router.get("/scrape-health", response_model=Result[dict[str, Any]], summary="指标抓取链路自检")
async def dashboard_scrape_health(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
):
    """抓取链路自身的健康（每个 target 最近成功/连续失败、待落桶积压、档位现状）。

    监控链路坏掉时大屏只会安静显示旧值或空值——这个端点是判断「数据源是否
    还活着」的入口。scraper 未启动返回 enabled=False。
    """
    scraper = get_scraper()
    if scraper is None:
        return success({"enabled": False, "reason": "metrics scraper not running"})
    return success({"enabled": True, **scraper.health()})


# ---- 平台总览屏（屏 1）/ 引擎历史与异常（屏 3）----


@router.get("/overview", response_model=Result[OverviewOut], summary="平台总览整屏（今日 vs 昨日同期）")
async def dashboard_overview(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
):
    """屏 1 整屏：双窗 KPI（对照=昨日同时刻）+ 小时双线趋势 + 上游构成 + 服务状态实时块。"""
    data = await overview_svc.overview(db)
    return success(OverviewOut(**data))


@router.get(
    "/engines/history",
    response_model=Result[EngineHistoryOut],
    summary="引擎实例 KV 历史（热力图）",
)
async def dashboard_engine_history(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[datetime | None, Query(alias="from", description=_FROM_DESC)] = None,
    to: Annotated[datetime | None, Query(description=_TO_DESC)] = None,
    window: Annotated[str | None, Query(description="已下线，改用 from/to", deprecated=True)] = None,
):
    """活跃实例 × 等宽桶的 KV 水位 / 抢占 / 抓到次数序列（llama.cpp 无 /metrics 渲染 --）。

    单元格宽度随跨度走（≤6h 为 5min、≤48h 为 1h、更长按日合并），取值见响应
    ``window.granularity``。
    """
    _reject_removed_params(window)
    data = await realtime_svc.engine_history(db, from_=from_, to=to)
    return success(EngineHistoryOut(**data))


@router.get("/anomaly", response_model=Result[AnomalyOut], summary="异常信息 + 上游健康")
async def dashboard_anomaly(
    _perm: None = Depends(require_permission(DASHBOARD_READ)),
    db: AsyncSession = Depends(get_db),
    from_: Annotated[datetime | None, Query(alias="from", description=_FROM_DESC)] = None,
    to: Annotated[datetime | None, Query(description=_TO_DESC)] = None,
    window: Annotated[str | None, Query(description="已下线，改用 from/to", deprecated=True)] = None,
):
    """异常面板：准入拒绝归因（rollup）+ 错误粗分类（request_log）+ 上游健康卡。"""
    _reject_removed_params(window)
    data = await anomaly_svc.anomaly(db, from_=from_, to=to)
    return success(AnomalyOut(**data))
