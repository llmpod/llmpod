"""基准测试统计：对请求样本算百分位、时间窗口聚合与全程汇总。

纯内存计算，不碰 HTTP 与数据库。三种模式共用同一套代码——窗口边界从哪来（固定
10 秒网格，还是阶梯的阶段切换时刻）由调用方给出，本模块只负责「把样本放进窗口、
算出数字」。

口径（改任何一条都要同步改 contract.STATISTIC_DEFINITIONS 并递增 STATISTICS_VERSION）：

- 请求数 / 用量 / 耗时按请求**结束时刻**归属到窗口；
- 百分位用 nearest-rank，对该窗口内全部有效样本排序计算，全程汇总对全程全部样本
  计算，不平均各窗口的百分位；
- token 用量只累加**成功**请求；上游没上报 usage 的样本不补 0，单独计「已知」数；
- 成功率 = 成功 / (成功 + 失败)，用户取消不入分母；
- 不可测的值一律 None（前端显示 —），不产出假零。

样本纳入后即被聚合成累积量、不再保留——一次长时压测的样本可达数十万条，逐条留存
没有消费者，却要占数百 MB 内存。
"""

from __future__ import annotations

from bisect import insort

from llmpod.apps.manager.benchmark.contract import (
    BenchmarkInterval,
    BenchmarkSummary,
    EndpointLanding,
    FailureBucket,
    IntervalStats,
    LandingSummary,
    Percentiles,
    RequestSample,
    nearest_rank,
)

# 状态词表（与 RequestSample.status 的取值一致）
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"

# 失败摘要的截断长度：够看出是哪类上游报错，又不把整段错误页塞进汇总
_DETAIL_MAX_CHARS = 200


def generation_speed(sample: RequestSample) -> float | None:
    """单个成功请求的生成速度（tok/s）：(输出 token − 1) / (末内容时刻 − 首内容时刻)。

    输出不足 2 个 token、没有首末内容时刻、或两个时刻相同（无有效时间差）时无值。
    非流式请求没有内容到达时刻，天然无值。
    """
    if sample.status != SUCCEEDED:
        return None
    if sample.output_tokens is None or sample.output_tokens < 2:
        return None
    if sample.first_content_ms is None or sample.last_content_ms is None:
        return None
    span_ms = sample.last_content_ms - sample.first_content_ms
    if span_ms <= 0:
        return None
    return (sample.output_tokens - 1) / span_ms * 1000.0


def _percentiles(sorted_values: list[float]) -> Percentiles:
    """对已升序的序列取四个百分位；空序列四项全为 None。"""
    return Percentiles(
        p50=nearest_rank(sorted_values, 50),
        p90=nearest_rank(sorted_values, 90),
        p95=nearest_rank(sorted_values, 95),
        p99=nearest_rank(sorted_values, 99),
    )


def _ratio(numerator: float, denominator: float | None) -> float | None:
    """比值；分母缺失或不为正时 None（没有样本就不产出数字，更不产出假零）。"""
    if denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def _tail_end(now_ms: float, start_ms: int, grid_end_ms: int) -> int:
    """尾窗终点（整数毫秒）：夹在 [起点, 网格边界] 之间。

    先比较后取整：此刻只要晚于起点，取整后终点就至少比起点大 1 毫秒——直接对不足
    1 毫秒的时刻做 int() 截断会把它压成 0，产出一个长度为 0 的「尾窗」，看起来像
    时间没有推进。此刻恰好在起点上（run 刚开始）时长度为 0 才是对的。
    """
    if now_ms >= grid_end_ms:
        return grid_end_ms
    if now_ms <= start_ms:
        return start_ms
    return max(int(now_ms), start_ms + 1)


class SampleAccumulator:
    """一组样本的累积量，既能算窗口统计，也能算全程汇总。

    样本按结束顺序到达。TTFT 与完整耗时各维护一个**有序**序列（``insort`` 插入），
    查百分位时不必每次重新排序——全程汇总量大，若每个落库周期对全部样本重排，
    会持续占用控制平面的事件循环。
    """

    def __init__(self) -> None:
        self.requests = 0
        self.succeeded = 0
        self.failed = 0
        self.cancelled = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_tokens = 0
        self.input_tokens_known = 0
        self.output_tokens_known = 0
        self.cached_tokens_known = 0
        self.usage_estimated = 0
        self.ttft_sorted: list[float] = []
        self.total_sorted: list[float] = []
        self._total_sum = 0.0
        self._speed_sum = 0.0
        self._speed_count = 0
        # 失败按 (错误类别, HTTP 状态) 分桶：计数 + 该桶最近一条错误摘要
        self.failure_counts: dict[tuple[str, int | None], int] = {}
        self.failure_details: dict[tuple[str, int | None], str | None] = {}

    def add(self, sample: RequestSample) -> None:
        """纳入一个已结束的样本。

        ``requests`` 只数成功与失败，已取消的不算：停止时被取消的请求没有测到模型的
        表现，计入会让列表里的「总请求数」比实际发出的有效请求多。
        """
        if sample.status == CANCELLED:
            self.cancelled += 1
            return
        self.requests += 1
        if sample.status == FAILED:
            self.failed += 1
            key = (sample.error_kind or "unknown", sample.http_status)
            self.failure_counts[key] = self.failure_counts.get(key, 0) + 1
            self.failure_details[key] = _truncate(sample.error_detail)
            return
        self.succeeded += 1
        if sample.usage_source == "estimated":
            self.usage_estimated += 1
        if sample.input_tokens is not None:
            self.input_tokens += sample.input_tokens
            self.input_tokens_known += 1
        if sample.output_tokens is not None:
            self.output_tokens += sample.output_tokens
            self.output_tokens_known += 1
        if sample.cached_tokens is not None:
            self.cached_tokens += sample.cached_tokens
            self.cached_tokens_known += 1
        ttft = sample.ttft_ms
        if ttft is not None:
            insort(self.ttft_sorted, ttft)
        total = sample.total_ms
        if total is not None:
            insort(self.total_sorted, total)
            self._total_sum += total
        speed = generation_speed(sample)
        if speed is not None:
            self._speed_sum += speed
            self._speed_count += 1

    def failure_buckets(self) -> list[FailureBucket]:
        """失败分桶，按数量降序；数量相同的按错误类别与状态码排序，保证输出稳定。"""
        keys = sorted(
            self.failure_counts,
            key=lambda key: (-self.failure_counts[key], key[0], key[1] if key[1] is not None else -1),
        )
        return [
            FailureBucket(
                error_kind=error_kind,
                http_status=http_status,
                count=self.failure_counts[(error_kind, http_status)],
                last_detail=self.failure_details.get((error_kind, http_status)),
            )
            for error_kind, http_status in keys
        ]


def _truncate(text: str | None) -> str | None:
    if text is None:
        return None
    if len(text) <= _DETAIL_MAX_CHARS:
        return text
    return text[:_DETAIL_MAX_CHARS] + "…"


def interval_stats(acc: SampleAccumulator, *, window_seconds: float | None) -> IntervalStats:
    """由累积量算一个时间窗口的统计。

    ``window_seconds`` 是该窗的真实秒数（尾窗不是整窗），给出时才算输出吞吐。
    「没有样本」与「有样本但不知道用量」都算不可测：吞吐、总量为 None。只有确实有
    样本且至少一条用量已知时，吞吐才是个数——否则会把「不知道」显示成 0 tok/s。
    """
    has_samples = acc.requests > 0
    output_known = acc.output_tokens_known > 0
    return IntervalStats(
        requests=acc.requests,
        succeeded=acc.succeeded,
        failed=acc.failed,
        cancelled=acc.cancelled,
        input_tokens=acc.input_tokens if acc.input_tokens_known else None,
        output_tokens=acc.output_tokens if output_known else None,
        input_tokens_known=acc.input_tokens_known,
        output_tokens_known=acc.output_tokens_known,
        usage_estimated=acc.usage_estimated,
        avg_input_tokens=_ratio(acc.input_tokens, acc.input_tokens_known),
        avg_output_tokens=_ratio(acc.output_tokens, acc.output_tokens_known),
        ttft_ms=_percentiles(acc.ttft_sorted),
        avg_generation_speed=_ratio(acc._speed_sum, acc._speed_count),
        output_throughput=_ratio(acc.output_tokens, window_seconds) if (has_samples and output_known) else None,
        mean_total_ms=_ratio(acc._total_sum, len(acc.total_sorted)),
        success_rate=_ratio(acc.succeeded, acc.succeeded + acc.failed),
    )


def landing_summary(
    request_ids: list[str],
    rows: dict[str, tuple[int, str, int]],
) -> LandingSummary:
    """落点分布：把成功请求按网关请求号对上调用日志行，按端点归并。

    ``request_ids`` 是成功样本的网关请求号；``rows`` 是请求号 → (endpoint_id,
    endpoint_name, retry_count)。调用日志里没查到的请求计入「未对账」——网关的计量行
    是异步落库的，定稿时最后一批可能还没写进去，所以只对一次、不重试。
    """
    by_endpoint: dict[int, EndpointLanding] = {}
    failover_requests = 0
    unmatched = 0
    for request_id in request_ids:
        row = rows.get(request_id)
        if row is None:
            unmatched += 1
            continue
        endpoint_id, endpoint_name, retry_count = row
        entry = by_endpoint.get(endpoint_id)
        if entry is None:
            entry = EndpointLanding(endpoint_id=endpoint_id, endpoint_name=endpoint_name, requests=0)
            by_endpoint[endpoint_id] = entry
        entry.requests += 1
        if retry_count > 0:
            failover_requests += 1
    return LandingSummary(
        by_endpoint=[by_endpoint[key] for key in sorted(by_endpoint)],
        failover_requests=failover_requests,
        unmatched_requests=unmatched,
    )


class RunCollector:
    """一次 run 的采集器：接收样本与会话起止事件，维护全程累积量与各窗口累积量。

    时间都以「相对 run 起点的毫秒偏移」表示，由调用方用单调时钟换算。窗口按固定
    毫秒数划分（``window_ms``）；阶梯模式由调用方传入阶段切换时刻作为额外边界。

    会话并发用起止事件算：事件按时间先后到达，维护「当前活跃数」，每个窗口记下它
    期间达到过的最大值。跨越多个窗口仍在进行的会话，在它经过的每个窗口里都算活跃
    ——新窗口建立时以当时的活跃数起步，而不是从 0 起。
    """

    def __init__(self, *, window_ms: int, boundaries_ms: list[int] | None = None) -> None:
        self.window_ms = window_ms
        # 阶梯的阶段切换时刻（升序、不含 0）；固定并发 / agent 没有额外边界
        self._boundaries = sorted({b for b in (boundaries_ms or []) if b > 0})
        # 窗口分界点（含起点 0）：定界只算一次，record() 每个样本都走这里，勿每次重建
        self._edges = [0, *self._boundaries]
        self.total = SampleAccumulator()
        self._windows: dict[int, SampleAccumulator] = {}
        self._window_peaks: dict[int, int] = {}
        self._window_targets: dict[int, int | None] = {}
        self._window_stage: dict[int, int | None] = {}
        self._window_revisions: dict[int, int] = {}
        self._highest_window = -1
        self._active = 0
        self.peak_active = 0
        self._succeeded_request_ids: list[str] = []

    # -- 窗口定位 -------------------------------------------------------------
    def _window_bounds(self, index: int) -> tuple[int, int]:
        """第 index 个窗口的 [起, 止) 毫秒偏移。必须与 :meth:`window_index` 互逆。

        有额外边界（阶梯）时窗口长度不等：0 → b1 → b2 → … → 最后一个边界；最后
        一个边界之后是排空期，按 ``window_ms`` 继续切。没有额外边界时是等宽网格。
        """
        if not self._boundaries:
            return index * self.window_ms, (index + 1) * self.window_ms
        edges = self._edges
        if index < len(edges) - 1:
            return edges[index], edges[index + 1]
        rest = index - (len(edges) - 1)
        tail_start = edges[-1]
        return tail_start + rest * self.window_ms, tail_start + (rest + 1) * self.window_ms

    def window_index(self, offset_ms: float) -> int:
        """一个时刻落在哪个窗口。必须与 :meth:`_window_bounds` 互逆。"""
        if not self._boundaries:
            return int(offset_ms // self.window_ms)
        edges = self._edges
        # 落在最后一个边界之后（含）：排空期，按 window_ms 继续数
        if offset_ms >= edges[-1]:
            return (len(edges) - 1) + int((offset_ms - edges[-1]) // self.window_ms)
        for i in range(len(edges) - 2, -1, -1):
            if offset_ms >= edges[i]:
                return i
        return 0

    def _ensure_window(self, index: int) -> SampleAccumulator:
        """确保 0..index 的窗口都已建立；新建的窗口以当前活跃会话数作为并发峰值起点。"""
        while self._highest_window < index:
            self._highest_window += 1
            new_index = self._highest_window
            self._windows[new_index] = SampleAccumulator()
            self._window_peaks[new_index] = self._active
            self._window_stage[new_index] = None
            self._window_targets[new_index] = None
        return self._windows[index]

    def set_stage(self, index: int, *, stage_index: int | None, target_concurrency: int | None) -> None:
        """标注某个窗口所属的阶段与目标并发（调度器在进入窗口时调用）。"""
        self._ensure_window(index)
        self._window_stage[index] = stage_index
        self._window_targets[index] = target_concurrency

    # -- 事件入口 -------------------------------------------------------------
    def session_started(self, offset_ms: float) -> None:
        """一个会话开始活跃（固定并发 / 阶梯里一次请求即一段会话）。"""
        self._active += 1
        self.peak_active = max(self.peak_active, self._active)
        index = self.window_index(offset_ms)
        self._ensure_window(index)
        if self._active > self._window_peaks[index]:
            self._window_peaks[index] = self._active

    def session_ended(self, offset_ms: float) -> None:
        """一个会话结束活跃。活跃数不会减到负数（起止事件理应成对）。

        先确保结束时刻所在的窗口已建立、再递减：新窗口以建立那一刻的活跃数作为
        峰值起点，若先递减，一个跨越多窗、恰在某个新窗口起点结束的会话就会在那个
        窗口里凭空消失。
        """
        self._ensure_window(self.window_index(offset_ms))
        self._active = max(self._active - 1, 0)

    def record(self, sample: RequestSample) -> None:
        """纳入一个已结束的样本：计入全程累积量，并归入它结束时刻所在的窗口。"""
        self.total.add(sample)
        if sample.status == SUCCEEDED and sample.gateway_request_id:
            self._succeeded_request_ids.append(sample.gateway_request_id)
        index = self.window_index(sample.end_ms)
        self._ensure_window(index).add(sample)

    # -- 读出 -----------------------------------------------------------------
    @property
    def succeeded_request_ids(self) -> list[str]:
        """成功样本的网关请求号（定稿时回查调用日志、统计落点分布用）。"""
        return self._succeeded_request_ids

    def timeline(self, now_ms: float) -> list[BenchmarkInterval]:
        """输出截至 ``now_ms`` 的时间窗口数组，并把尾窗的 revision 加一。

        尾窗的终点按真实长度算，不按整窗截断：运行中就是「现在」（``now_ms``）；
        定稿时调用方传入的 ``now_ms`` 是排空结束的时刻，必然不早于最后一个样本的
        结束时刻，所以两种情况是同一个式子。终点不早于起点、不越过网格边界。
        没有任何样本结束在其中的窗口，各指标为 None。

        revision 只对尾窗有意义：它在运行期会被反复读出且内容在变，前端靠
        ``(sequence, revision)`` 判断要不要重画；非尾窗一经关闭就不再变化，revision
        停在它成为尾窗时累加到的值。
        """
        out: list[BenchmarkInterval] = []
        if now_ms < 0:
            now_ms = 0.0
        # 尾窗 = 「此刻」所在的窗口；但此刻恰好落在窗口边界上时，刚关上的那一窗才是
        # 尾窗——否则会多出一个长度为 0 的窗口。已建立过的窗口不能丢，取两者较大者。
        now_index = self.window_index(now_ms)
        if now_index > 0 and self._window_bounds(now_index)[0] >= now_ms:
            now_index -= 1
        last_index = max(self._highest_window, now_index, 0)
        self._ensure_window(last_index)
        self._window_revisions[last_index] = self._window_revisions.get(last_index, 0) + 1
        for index in range(last_index + 1):
            start_ms, grid_end_ms = self._window_bounds(index)
            if index == last_index:
                end_ms = _tail_end(now_ms, start_ms, grid_end_ms)
            else:
                end_ms = grid_end_ms
            acc = self._windows[index]
            seconds = (end_ms - start_ms) / 1000.0
            out.append(
                BenchmarkInterval(
                    sequence=index,
                    revision=self._window_revisions.get(index, 0),
                    start_ms=start_ms,
                    end_ms=end_ms,
                    stage_index=self._window_stage.get(index),
                    target_concurrency=self._window_targets.get(index),
                    active_conversations_peak=self._window_peaks.get(index, 0),
                    stats=interval_stats(acc, window_seconds=seconds),
                )
            )
        return out

    def summary(
        self,
        *,
        elapsed_ms: float,
        inflight: int,
        landing: LandingSummary | None = None,
        progress: int = 0,
        client_limited: bool = False,
    ) -> BenchmarkSummary:
        """全程汇总：对全程累积量统一计算，与窗口用同一套口径。

        ``elapsed_ms`` 与 ``inflight`` 由执行器给出——实际时长是「当前时刻（定稿时为
        结束时刻）− 起点时刻」，在途请求数是「已派发未结束」的请求数。这两个量本采集器
        只靠会话起止事件推不出来（一个会话里可串行发多个请求），故不自行推导。
        """
        stats = interval_stats(self.total, window_seconds=None)
        elapsed_seconds = max(elapsed_ms, 0.0) / 1000.0
        return BenchmarkSummary(
            requests=stats.requests,
            succeeded=stats.succeeded,
            failed=stats.failed,
            cancelled=stats.cancelled,
            inflight=inflight,
            success_rate=stats.success_rate,
            input_tokens=stats.input_tokens,
            output_tokens=stats.output_tokens,
            cached_tokens=self.total.cached_tokens if self.total.cached_tokens_known else None,
            cached_tokens_known=self.total.cached_tokens_known,
            usage_estimated=stats.usage_estimated,
            input_tokens_known=stats.input_tokens_known,
            output_tokens_known=stats.output_tokens_known,
            cached_token_rate=_ratio(self.total.cached_tokens, self.total.input_tokens)
            if self.total.cached_tokens_known
            else None,
            avg_input_tokens=stats.avg_input_tokens,
            avg_output_tokens=stats.avg_output_tokens,
            elapsed_seconds=elapsed_seconds,
            ttft_ms=stats.ttft_ms,
            avg_generation_speed=stats.avg_generation_speed,
            output_throughput=_ratio(self.total.output_tokens, elapsed_seconds)
            if stats.requests > 0 and self.total.output_tokens_known > 0
            else None,
            mean_total_ms=stats.mean_total_ms,
            active_conversations_peak=self.peak_active,
            failures=self.total.failure_buckets(),
            landing=landing or LandingSummary(),
            progress=progress,
            client_limited=client_limited,
        )


__all__ = [
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "generation_speed",
    "SampleAccumulator",
    "interval_stats",
    "landing_summary",
    "RunCollector",
]
