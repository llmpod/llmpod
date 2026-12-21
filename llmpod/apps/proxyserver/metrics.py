"""API 网关管道指标（prometheus_client 模块级单例）。

埋点原则：一次请求只打一个点——收尾出口（成功/失败/中断）或拒绝出口二选一；
业务管道只调本模块的打点函数，不感知差分/物化/存储的存在。标签值统一 str
（数值 ID 转字符串，None→空串），指标名带 ``llmpod_proxy_`` 前缀，由
``/metrics`` 端点以 Prometheus 文本导出。管理端另取有界的业务增量。
"""

from __future__ import annotations

from bisect import bisect_left
from functools import lru_cache
from time import monotonic
from uuid import uuid4

from prometheus_client import Counter, Gauge, Histogram

from llmpod.apps.proxyserver.usage_cache import extract_cached_tokens, usage_totals
from llmpod.config.settings import settings
from llmpod.core.proxy_stats import LATENCY_BUCKETS as _LATENCY_BUCKETS
from llmpod.core.proxy_stats import MAX_STATS_ROWS, StatsBatch, StatsRow

# 两项均来自网关内部枚举。用户输入、数据库 ID 和可变的路由配置不注册为时间序列。
_BASE_LABELS = ("operation", "upstream_type")

requests_total = Counter(
    "llmpod_proxy_requests_total",
    "管道出口请求数（含拒绝）",
    (*_BASE_LABELS, "status"),
)
rejects_total = Counter(
    "llmpod_proxy_rejects_total",
    "准入拒绝数（按原因分类）",
    (*_BASE_LABELS, "reject_reason"),
)
redis_degraded_total = Counter(
    "llmpod_proxy_redis_degraded_total",
    "Redis 熔断降级放行的请求数（限流/配额未执行）",
)
retries_total = Counter(
    "llmpod_proxy_retries_total",
    "failover 重试次数（首试成功=0）",
    _BASE_LABELS,
)
tokens_total = Counter(
    "llmpod_proxy_tokens_total",
    "token 计数（kind=prompt/completion/total/cached）",
    (*_BASE_LABELS, "kind"),
)
request_latency_ms = Histogram(
    "llmpod_proxy_request_latency_ms",
    "端到端延迟（毫秒）",
    _BASE_LABELS,
    buckets=_LATENCY_BUCKETS,
)
ttft_ms = Histogram(
    "llmpod_proxy_ttft_ms",
    "流式首帧延迟（毫秒；非流式无样本）",
    _BASE_LABELS,
    buckets=_LATENCY_BUCKETS,
)
in_flight_requests = Gauge(
    "llmpod_proxy_in_flight_requests",
    "当前在途请求数（管道入口+1、所有出口-1）",
)
stream_requests_total = Counter(
    "llmpod_proxy_stream_requests_total",
    "流式请求数（含中断）",
    _BASE_LABELS,
)
stats_dropped_total = Counter("llmpod_proxy_stats_dropped_total", "业务统计缓冲区已满时丢弃的新增维度打点数")


class StatsBuffer:
    """单事件循环、单管理端。只保留当前增量和一个待确认批次。"""

    def __init__(self, max_rows: int = MAX_STATS_ROWS):
        self._max_rows = max_rows
        self._rows: dict[tuple, StatsRow] = {}
        self._pending: StatsBatch | None = None
        self._started = monotonic()
        self._dropped = 0

    def row(self, labels: dict, status: str = "", reason: str = "") -> StatsRow | None:
        if not settings.metrics_token:
            return None
        # 未命中路由的名字来自用户输入，不能据此分组。
        model = "" if reason == "model_not_found" else (labels.get("model_alias") or "")[:255]
        tenant_id = labels.get("tenant_id")
        api_key_id = labels.get("api_key_id")
        endpoint_id = labels.get("endpoint_id")
        deployment_id = labels.get("deployment_id")
        engine = labels.get("engine")
        operation = labels.get("operation")
        upstream_type = labels.get("upstream_type")
        key = (
            tenant_id,
            api_key_id,
            model,
            endpoint_id,
            deployment_id,
            engine,
            operation,
            upstream_type,
            status,
            reason,
        )
        row = self._rows.get(key)
        if row is not None:
            return row
        if len(self._rows) >= self._max_rows:
            self._dropped += 1
            stats_dropped_total.inc()
            return None
        # 只在新分组创建时构造标签，平台租户 ID 0 也要保留。
        dimensions = {}
        if tenant_id not in (None, ""):
            dimensions["tenant_id"] = str(tenant_id)
        if api_key_id not in (None, ""):
            dimensions["api_key_id"] = str(api_key_id)
        if model:
            dimensions["model_alias"] = model
        if endpoint_id not in (None, ""):
            dimensions["endpoint_id"] = str(endpoint_id)
        if deployment_id not in (None, ""):
            dimensions["deployment_id"] = str(deployment_id)
        if engine:
            dimensions["engine"] = engine
        if operation:
            dimensions["operation"] = operation
        if upstream_type:
            dimensions["upstream_type"] = upstream_type
        if status:
            dimensions["status"] = status
        if reason:
            dimensions["reject_reason"] = reason
        row = StatsRow(labels=dimensions)
        self._rows[key] = row
        return row

    def export(self, ack: str | None) -> bytes:
        # 重传只冻结增量和覆盖时长。瞬时水位每次重新采样，不能沿用丢包前的值。
        active = int(in_flight_requests._value.get())
        if self._pending and ack != self._pending.batch_id:
            self._pending.in_flight = active
            return self._pending.model_dump_json(exclude_defaults=True).encode()
        now = monotonic()
        batch = StatsBatch(
            batch_id=uuid4().hex,
            in_flight=active,
            interval_seconds=now - self._started,
            rows=list(self._rows.values()),
            dropped=self._dropped,
        )
        payload = batch.model_dump_json(exclude_defaults=True).encode()
        self._pending = batch
        self._started = now
        self._rows.clear()
        self._dropped = 0
        return payload


stats = StatsBuffer()


def _observe(buckets: list[int], ms: int) -> None:
    for i in range(bisect_left(_LATENCY_BUCKETS, ms), len(buckets)):
        buckets[i] += 1


def _norm_labels(labels: dict) -> tuple[str, str]:
    return labels.get("operation") or "", labels.get("upstream_type") or ""


@lru_cache(maxsize=8192)
def _bound(metric, labels: tuple[str, ...], *extra: str):
    """复用已绑定的指标，避免每次计量重复排序和校验同一组标签。

    指标在进程生命周期内一直注册。只缓存子指标引用，计数和采样仍逐次更新。
    """
    return metric.labels(*labels, *extra)


def enter_request() -> None:
    """管道入口：在途 gauge +1。"""
    in_flight_requests.inc()


def exit_request() -> None:
    """管道出口（所有出口，含拒绝/异常）：在途 gauge -1。"""
    in_flight_requests.dec()


def record_reject(reason: str, labels: dict) -> None:
    """拒绝打点：requests_total(status=rejected) + rejects_total(reason)。"""
    norm = _norm_labels(labels)
    _bound(requests_total, norm, "rejected").inc()
    _bound(rejects_total, norm, reason).inc()
    if row := stats.row(labels, "rejected", reason):
        row.requests += 1


def _metric_tokens(usage: dict) -> tuple[int, int, int, int]:
    """上游的异常计数不能污染 Prometheus 或让管理端一直拒收同一批。"""
    try:
        counts = (*usage_totals(usage), extract_cached_tokens(usage) or 0)
    except TypeError:  # 上游返回字符串等异常类型，无法加总
        return 0, 0, 0, 0
    if any(type(n) is not int or n < 0 or n >= 2**63 for n in counts):
        return 0, 0, 0, 0
    return counts


def record_outcome(
    labels: dict, *, status: str, usage: dict | None, latency_ms: int | None, retry_count: int = 0, stream: bool = False
) -> None:
    """收尾出口打点（成功/失败/中断共用；labels 含选路后的完整维度）。

    latency_ms 为空（异常路径未计时）时跳过直方图样本；usage 为空跳过 token 计数。
    """
    norm = _norm_labels(labels)
    _bound(requests_total, norm, status).inc()
    if retry_count > 0:
        _bound(retries_total, norm).inc(retry_count)
    if stream:
        _bound(stream_requests_total, norm).inc()
    prompt = completion = total = cached = 0
    if isinstance(usage, dict) and usage:
        prompt, completion, total, cached = _metric_tokens(usage)
        if prompt:
            _bound(tokens_total, norm, "prompt").inc(prompt)
        if completion:
            _bound(tokens_total, norm, "completion").inc(completion)
        if total:
            _bound(tokens_total, norm, "total").inc(total)
        if cached:
            _bound(tokens_total, norm, "cached").inc(cached)
    if latency_ms is not None:
        _bound(request_latency_ms, norm).observe(latency_ms)
    if row := stats.row(labels, status):
        row.requests += 1
        row.retry_count += retry_count
        row.stream_requests += int(stream)
        row.prompt_tokens += prompt
        row.completion_tokens += completion
        row.total_tokens += total
        row.cached_tokens += cached
        if latency_ms is not None:
            row.latency_sum_ms += latency_ms
            row.latency_count += 1
            _observe(row.latency_buckets, latency_ms)


def record_ttft(labels: dict, ttft_ms_value: int) -> None:
    """TTFT 打点（流式首个事件时调用一次）。"""
    _bound(ttft_ms, _norm_labels(labels)).observe(ttft_ms_value)
    if row := stats.row(labels):
        row.ttft_sum_ms += ttft_ms_value
        row.ttft_count += 1
        _observe(row.ttft_buckets, ttft_ms_value)


def outcome_labels(ctx, entry, target, operation: str) -> dict:
    """从管道上下文组装完整维度标签（收尾出口用；与 build_record 同源字段）。"""
    return {
        "tenant_id": ctx.tenant_id if ctx is not None else None,
        "api_key_id": ctx.key_id if ctx is not None else None,
        "model_alias": entry.name if entry is not None else None,
        "endpoint_id": target.endpoint_id if target is not None else None,
        "deployment_id": target.deployment_id if target is not None else None,
        "engine": target.engine_type if target is not None else None,
        "operation": operation,
        "upstream_type": target.upstream_type if target is not None else None,
    }
