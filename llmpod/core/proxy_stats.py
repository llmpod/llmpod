"""Proxy 与管理端共用的按抓取周期汇总的增量格式。"""

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, Field

STATS_MEDIA_TYPE = "application/vnd.llmpod.proxy-stats.v1+json"
STATS_ACK_HEADER = "X-LLMPod-Stats-Ack"
MAX_STATS_ROWS = 32_768
LATENCY_BUCKETS = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000)
_BUCKET_COUNT = len(LATENCY_BUCKETS) + 1  # 含 +Inf
_Buckets = Annotated[list[int], Field(min_length=_BUCKET_COUNT, max_length=_BUCKET_COUNT)]


@dataclass(slots=True)
class StatsRow:
    """一组业务维度的统计量，直方图和 metric_rollup 一样使用累积桶。"""

    labels: dict[str, str]
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    retry_count: int = 0
    stream_requests: int = 0
    latency_sum_ms: int = 0
    latency_count: int = 0
    latency_buckets: _Buckets = field(default_factory=lambda: [0] * _BUCKET_COUNT)
    ttft_sum_ms: int = 0
    ttft_count: int = 0
    ttft_buckets: _Buckets = field(default_factory=lambda: [0] * _BUCKET_COUNT)
    in_flight_peak: int = 0


class StatsBatch(BaseModel):
    """管理端在下一次成功拉取时确认上一批的 ID。"""

    batch_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    in_flight: int
    # 网关两次切批之间的实际秒数。旧版未上报时由采集侧估算。
    interval_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    rows: list[StatsRow] = Field(max_length=MAX_STATS_ROWS)
    dropped: int = 0
