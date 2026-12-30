"""平台总览、趋势与统计。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class SummaryOut(BaseModel):
    """顶部摘要卡（6 个指标；时间窗由前端 from/to 决定，在线节点为实时值）。"""

    calls: int = Field(..., description="窗口内调用次数（触达上游：成功+上游错误+中断，拒绝不参与）")
    active_models: int = Field(..., description="窗口内有流量的模型数（去重）")
    active_tenants: int = Field(..., description="窗口内有调用的租户数（去重；平台 Key 不计入）")
    avg_ttft_ms: int | None = Field(None, description="平均首帧延迟（毫秒，仅流式）")
    error_rate: float = Field(..., description="错误率 0-1（错误 / 触达上游请求）")
    total_tokens: int = Field(..., description="窗口内总 token")
    online_nodes: int = Field(..., description="在线节点数（实时，不受时间窗约束）")
    total_nodes: int = Field(..., description="节点总数（实时）")


class TrendPointOut(BaseModel):
    """调用趋势单点（近 N 天逐日）。"""

    date: str = Field(..., description="日期（ISO8601，本地时区）")
    call_count: int = Field(..., description="当日调用量（触达上游）")
    error_rate: float = Field(..., description="当日错误率 0-1")


class ModelStatOut(BaseModel):
    """模型统计行。"""

    model: str | None = Field(None, description="模型名（对外别名）")
    call_count: int = Field(..., description="调用量")
    ratio: float = Field(..., description="占比 0-1（相对全模型总调用量）")
    avg_latency_ms: int | None = Field(None, description="平均端到端延迟（毫秒；无样本为 null）")
    avg_ttft_ms: int | None = Field(None, description="平均首帧延迟（毫秒；仅流式）")
    error_rate: float = Field(..., description="错误率 0-1")
    truncation_rate: float | None = Field(
        None,
        description="该模型窗口内**被输出上限截断**的占比 0-1（finish_reason=length|max_tokens；"
        "分母只数结束原因已知的请求，无此类行为 null）",
    )
    tokens: int = Field(..., description="消耗 Token 总数")


class TenantStatOut(BaseModel):
    """租户统计行。"""

    tenant_id: int = Field(..., description="租户ID")
    tenant: str = Field(..., description="租户名")
    call_count: int = Field(..., description="调用量")
    ratio: float = Field(..., description="占比 0-1（相对全租户总调用量）")


class ScreenClusterOut(BaseModel):
    """大屏·集群 GPU 池行。"""

    id: int = Field(..., description="集群ID")
    name: str = Field(..., description="集群名称")
    node_count: int = Field(..., description="集群下节点总数")
    online_node_count: int = Field(..., description="集群下在线节点数")
    gpu_count: int = Field(..., description="集群下 GPU 总数")
    gpu_utilization: float | None = Field(
        None, description="GPU 核心利用率均值 0-100（在线节点按卡数加权；无实时数据为 null）"
    )
    used_vram_gb: float | None = Field(None, description="已用显存求和（GB；无实时数据为 null）")
    total_vram_gb: float | None = Field(None, description="显存总量求和（GB；无实时数据为 null）")


class ScreenDeployCountsOut(BaseModel):
    """大屏·部署状态计数（deleting 为瞬态不展示）。"""

    running: int = Field(..., description="运行中")
    creating: int = Field(..., description="部署中")
    stopped: int = Field(..., description="已停止")
    failed: int = Field(..., description="失败")


class ScreenRecentDeploymentOut(BaseModel):
    """大屏·最近部署行。"""

    id: str = Field(..., description="部署ID")
    name: str = Field(..., description="部署名称")
    status: str = Field(..., description="部署状态：creating | running | failed | stopped | deleting")


class ScreenEventOut(BaseModel):
    """大屏·事件流行。"""

    type: str = Field(..., description="事件类型：info | success | warning | error")
    text: str = Field(..., description="事件文本（人话，可直接渲染）")
    time: str | None = Field(None, description="事件时间（格式化字符串）")


class ScreenOut(SummaryOut):
    """总览大屏整屏聚合（单请求喂饱首页）。统计卡 = Summary 全字段（同源）+ GPU/集群/部署/事件。"""

    gpu_online: int = Field(..., description="在线 GPU 数（实时）")
    gpu_total: int = Field(..., description="GPU 总数（实时）")
    clusters: list[ScreenClusterOut] = Field(..., description="集群 GPU 池")
    deployments: ScreenDeployCountsOut = Field(..., description="部署状态计数")
    recent_deployments: list[ScreenRecentDeploymentOut] = Field(..., description="最近部署（按更新时间倒序）")
    events: list[ScreenEventOut] = Field(..., description="事件流（审计+部署日志 MERGE，按时间倒序）")


class OverviewKpiCardOut(BaseModel):
    """单张 KPI 卡（delta 量纲按卡而用；昨日无数据时 delta 全 null）。"""

    value: float | int | None = Field(None, description="当前值（无样本为 null）")
    delta_pct: float | None = Field(None, description="昨日同期 %")
    delta: float | int | None = Field(None, description="绝对数差（计数类）")
    delta_pp: float | None = Field(None, description="百分点差（比率类）")
    delta_ms: int | None = Field(None, description="毫秒差（延迟类）")
    week_total: int | None = Field(None, description="本周累计（新增租户卡）")


class OverviewTrendPointOut(BaseModel):
    hour: int = Field(..., description="窗内小时偏移（0 = 今日零点）")
    calls: int = Field(..., description="今日该小时调用量（触达上游）")
    calls_yesterday: int = Field(..., description="昨日同一小时调用量（未走到的时段为 0）")


class OverviewTrendOut(BaseModel):
    points: list[OverviewTrendPointOut]
    today_total: int
    yesterday_same_period_total: int


class OverviewUpstreamCardOut(BaseModel):
    share: float = Field(..., description="占今日上游请求总量 0-1")
    success_rate: float | None = Field(None, description="成功率 0-1（无触达请求为 null）")


class OverviewUpstreamProviderOut(BaseModel):
    name: str
    share: float
    success_rate: float | None


class OverviewUpstreamOut(BaseModel):
    local: OverviewUpstreamCardOut
    external: OverviewUpstreamCardOut
    providers: list[OverviewUpstreamProviderOut]


class OverviewServiceOut(BaseModel):
    """服务状态实时块（与指标时间窗无关）。"""

    online_models: int = Field(..., description="RUNNING 部署覆盖的模型数（去重）")
    replicas: int = Field(..., description="活跃实例数（RUNNING/READY/STARTING）")
    engine_mix: dict[str, int] = Field(..., description="引擎 → 活跃实例数")
    deployments: ScreenDeployCountsOut
    recent_deployments: list[ScreenRecentDeploymentOut]
    nodes: dict[str, int] = Field(..., description="{online, total}")
    gpu: dict[str, int] = Field(..., description="{online, total}")
    clusters: list[ScreenClusterOut]


class OverviewOut(BaseModel):
    """平台总览整屏（今日 vs 昨日同期 + 趋势双线 + 上游构成 + 服务状态，一次往返）。"""

    ts: str
    window: dict[str, str] = Field(..., description="{from: 今日零点, to: 现在}")
    kpi: dict[str, OverviewKpiCardOut] = Field(
        ...,
        description=("calls/active_tenants/active_models/new_tenants/success_rate/avg_ttft_ms（delta 对照昨日同期）"),
    )
    trend: OverviewTrendOut = Field(..., description="小时双线（今日 vs 昨日同期）")
    upstream: OverviewUpstreamOut
    service: OverviewServiceOut
