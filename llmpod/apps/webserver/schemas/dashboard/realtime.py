"""实时大屏与 Token 汇总。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RealtimeKpiOut(BaseModel):
    """KPI 卡（字段按卡而用：速率卡用 delta_pct，比率卡用 delta_pp，延迟卡用 delta_ms，
    计数/上下文卡用 delta）。

    ``in_flight`` 附 peak（窗口峰值）；``kv_cache_util`` 附 instance_id（最忙实例）。
    """

    value: float | None = Field(None, description="当前值（无样本时 null，前端渲染 -- 而非 0）")
    delta_pct: float | None = Field(None, description="环比对照窗 %（对照窗无数据为 null）")
    delta_pp: float | None = Field(None, description="环比百分点（比率类 0-1 小数的差 ×100）")
    delta_ms: int | None = Field(None, description="环比毫秒差（延迟类）")
    delta: float | None = Field(None, description="环比绝对差（计数/上下文类，无百分比意义时用）")
    peak: int | None = Field(None, description="窗口内峰值（在途卡）")
    instance_id: str | None = Field(None, description="最忙实例（KV 水位卡）")


class RealtimeWindowOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(..., alias="from", description="窗口起点 ISO8601")
    to: str = Field(..., description="窗口终点 ISO8601（=响应生成时刻）")
    granularity: str = Field(..., description="槽宽（如 30s / 5m）")
    source: str = Field(..., description="hot = 内存热层；cold = 5min 桶（scraper 未启动/热层无覆盖时回落）")
    age_ms: int | None = Field(None, description="热层最后一轮抓取年龄（毫秒）；冷层为 null")


class RealtimeTrendPointOut(BaseModel):
    ts: str
    qpm: float
    tpm: float
    prompt_tpm: float
    completion_tpm: float
    requests: int = Field(..., description="槽内请求计数（多日堆叠图的计数轴）")
    latency_avg_ms: int | None = Field(None, description="槽内平均延迟（毫秒；无样本为 null）")


class RealtimeTrendOut(BaseModel):
    baseline: dict[str, float] = Field(..., description="首槽绝对值（索引化基准）；键缺省 = 基准 ≤0，该序列不能索引")
    points: list[RealtimeTrendPointOut]


class RealtimeSeriesPointOut(BaseModel):
    ts: str
    value: float


class RealtimeTotalPointOut(BaseModel):
    ts: str
    tpm: float


class RealtimeCompositionItemOut(BaseModel):
    key: str = Field(..., description="维度成员；__other__ = top-5 外的长尾合并（含热层 key 上界折叠）")
    tpm: list[RealtimeSeriesPointOut]
    requests: list[RealtimeSeriesPointOut] = Field(
        ...,
        description="逐槽请求计数（与 tpm 同网格对齐；谁在涨/谁在跌由前端本地计算连续涨跌）",
    )


class RealtimeHistOut(BaseModel):
    """延迟/首帧延迟分布（cumulative 直方图桶）。"""

    buckets: list[int] = Field(..., description="13 个累计桶计数（第 i 位 = ≤ bounds[i] 的样本数，末位 = 总数）")
    bounds: list[float | None] = Field(..., description="桶上界（毫秒），末位 None = +Inf")
    avg_ms: int | None = Field(None, description="窗口平均（毫秒；无样本为 null）")
    slow_ratio: float | None = Field(None, description="超阈值样本占比（latency>2500ms / ttft>1000ms）")


class RealtimeLenHistOut(BaseModel):
    """长度分布（输入/输出 token），来自 request_log 逐请求落账。"""

    buckets: list[int] = Field(..., description="9 个累计桶计数（第 i 位 = ≤ bounds[i] 的请求数，末位 = 总数）")
    bounds: list[int | None] = Field(..., description="长度上界（token），末位 None = +Inf")
    avg_tokens: int | None = Field(None, description="平均长度（token；无样本为 null）")


class RealtimeDistributionOut(BaseModel):
    """分布面板：延迟/首字来自 rollup 直方图，长度来自 request_log 落账行。"""

    latency: RealtimeHistOut | None
    ttft: RealtimeHistOut | None
    prompt_len: RealtimeLenHistOut | None = Field(
        None, description="输入长度分布（**窗口内无落账行或全为 0 token 时为 null**）"
    )
    generation_len: RealtimeLenHistOut | None = Field(None, description="输出长度分布（同上）")


class RealtimeCompositionOut(BaseModel):
    dim: str
    total: list[RealtimeTotalPointOut]
    items: list[RealtimeCompositionItemOut]


class RealtimeEngineOut(BaseModel):
    instance_id: str
    deployment_id: str
    deployment_name: str | None = Field(None, description="部署显示名")
    engine: str | None = None
    rank: int
    status: str
    ok: bool = Field(..., description="false = 最近一轮抓取失败或从未抓到，指标字段不可信")
    metrics_expected: bool = Field(
        True,
        description="false = 实例无 API 端点（PP 多机 headless worker / 未就绪），不暴露 /metrics 属预期而非抓取故障",
    )
    kv_cache_util: float | None = None
    running_requests: float | None = None
    waiting_requests: float | None = None
    prefix_cache_hit_rate: float | None = None
    num_preemptions: float | None = None
    age_ms: int | None = Field(None, description="快照年龄（毫秒）——慢档期最长为慢档间隔，前端照实标注")


class RealtimeOut(BaseModel):
    """实时大屏整屏（KPI + 趋势 + 构成 + 分布 + 引擎网格，一次往返）。"""

    ts: str
    window: RealtimeWindowOut
    kpi: dict[str, RealtimeKpiOut] = Field(
        ...,
        description=(
            "键：qps/tpm/calls/total_tokens_kpi/avg_context/truncation_rate/output_tps/in_flight/error_rate/"
            "p95_ms/cache_hit_rate/latency_avg_ms/ttft_avg_ms/kv_cache_util/waiting_requests。"
            "除 truncation_rate 与 output_tps 来自 request_log 逐请求落账（不受 window.source 影响）外，"
            "其余均来自 metric_rollup/热层"
        ),
    )
    trend: RealtimeTrendOut
    composition: RealtimeCompositionOut
    distribution: RealtimeDistributionOut | None = Field(
        None, description="四张分布：延迟/首字来自 rollup 直方图，输入/输出长度来自 request_log 落账行"
    )
    engines: list[RealtimeEngineOut]


class TokenRowOut(BaseModel):
    key: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int = Field(..., description="其中缓存：input 的子集，不得加进合计")
    total_tokens: int = Field(..., description="= input + output（不含 cached 再加）")
    ratio: float


class TokenOtherOut(TokenRowOut):
    count: int = Field(..., description="被折叠的长尾成员数")


class TokenTotalOut(BaseModel):
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    total_tokens: int


class TokensOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    dim: str
    from_: str = Field(..., alias="from")
    to: str
    rows: list[TokenRowOut]
    other: TokenOtherOut | None = None
    total: TokenTotalOut
