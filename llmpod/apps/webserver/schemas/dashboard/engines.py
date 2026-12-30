"""引擎历史与异常。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class EngineHistoryPointOut(BaseModel):
    ts: str = Field(..., description="桶起点 ISO8601")
    kv_avg: float | None = Field(None, description="KV 水位格内均值 0-1（按抓取次数加权；无样本 null）")
    kv_max: float | None = Field(None, description="KV 水位格内峰值 0-1")
    preemptions: int = Field(..., description="格内抢占增量")
    samples: int = Field(..., description="格内成功抓取次数之和（0=没抓到，非水位为 0；亦是 kv_avg 的权重）")


class EngineHistoryInstanceOut(BaseModel):
    instance_id: str
    deployment_id: str
    deployment_name: str | None
    engine: str | None
    rank: int
    status: str
    series: list[EngineHistoryPointOut] = Field(
        ..., description="等宽桶序列（宽度见 window.granularity）；缺行=空档，不伪造 0"
    )


class EngineHistoryOut(BaseModel):
    window: dict[str, str] = Field(..., description="{from, to, granularity}")
    instances: list[EngineHistoryInstanceOut]


class AnomalyItemOut(BaseModel):
    kind: str = Field(..., description="类别：拒绝原因（rate_limited/...）或错误粗分类（upstream_timeout/...）")
    count: int
    share: float = Field(..., description="占异常总量（错误+拒绝）的 0-1")
    side: str = Field(..., description="rejected = 准入拒绝（rollup）；error = 上游错误（request_log）")


class AnomalyBlockOut(BaseModel):
    total: int = Field(..., description="错误 + 拒绝计数合计")
    ratio: float = Field(..., description="占窗口总请求（rollup 同窗）的 0-1")
    items: list[AnomalyItemOut]


class AnomalyUpstreamCardOut(BaseModel):
    success_rate: float | None
    latency_avg_ms: int | None
    qpm: float = Field(..., description="窗口内每分钟触达请求数")


class AnomalyUpstreamProviderOut(BaseModel):
    name: str
    success_rate: float | None
    latency_avg_ms: int | None
    qpm: float


class AnomalyUpstreamOut(BaseModel):
    local: AnomalyUpstreamCardOut | None
    external: AnomalyUpstreamCardOut | None
    providers: list[AnomalyUpstreamProviderOut]


class AnomalyOut(BaseModel):
    ts: str
    window: dict[str, str]
    anomaly: AnomalyBlockOut
    upstream: AnomalyUpstreamOut
