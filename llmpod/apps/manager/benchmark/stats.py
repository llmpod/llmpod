"""基准测试统计：对请求样本算百分位、时间窗口聚合与全程汇总。

纯内存计算，不碰 HTTP 与数据库。三种模式共用同一套代码——窗口边界从哪来（固定
10 秒网格，还是阶梯的阶段切换时刻）由调用方给出，本模块只负责「把样本放进窗口、
算出数字」。

口径（改任何一条都要同步改 contract.STATISTIC_DEFINITIONS 并递增 STATISTICS_VERSION）：

- 请求数 / 延时 / 成功率 / 每请求均值按请求**结束时刻**归属到窗口；百分位用
  nearest-rank，对该窗口内全部有效样本排序计算，全程汇总对全程全部样本计算，
  不平均各窗口的百分位；
- **产出量按区间分布**：成功请求的输出 token 摊到它的 decode 区间（首内容时刻到
  结束时刻），输入 / 缓存 token 记在派发窗（引擎 prefill 时消费）。闭环并发下完成
  时刻会扎堆（同质负载整批同刻完成），产出全记在完成窗会把真实平滑的发射曲线记成
  「空窗—尖峰」交替；按区间摊分后各窗反映引擎在该窗的真实产出；
- **实时层**（:meth:`RunCollector.stream_observer`）：流式内容增量到达即折算入账，
  窗口关闭即定稿、不回填，供实时页画当前速度；最终失败 / 取消的请求已收到的部分
  照常计入；
- token 用量只累加**成功**请求（摊分与实时层同理：报告层失败不计）；上游没上报
  usage 的样本不补 0，单独计「已知」数；非流式没有到达时刻，输出整笔记完成窗
  （其响应本来就是末端一次到达）；
- 成功率 = 成功 / (成功 + 失败)，用户取消不入分母；
- 请求数 / 延时 / 成功率不可测时为 None（前端显示 —）；产出量在引擎该窗确实没有
  已计量产出时是 0（真零，不是 None）。

样本纳入后即被聚合成累积量、不再保留——一次长时压测的样本可达数十万条，逐条留存
没有消费者，却要占数百 MB 内存。
"""

from __future__ import annotations

from bisect import insort
from collections.abc import Callable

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
        # 产出量按区间分布记账：全程拿全额（精确整数），窗口拿摊分份额（float 累加、
        # 读出时取整）。与下面的完成口径合计是两套数，互不代偿
        self.input_tokens = 0.0
        self.output_tokens = 0.0
        self.cached_tokens = 0.0
        self.input_tokens_known = 0
        self.output_tokens_known = 0
        self.cached_tokens_known = 0
        self.usage_estimated = 0
        # 完成时刻归窗的用量合计：每请求均值（avg_*）的分子。均值是「该窗完成的请求
        # 平均用了多少」的完成口径统计，不能拿摊分份额当分子
        self._input_at_completion = 0
        self._output_at_completion = 0
        self._cached_at_completion = 0
        self.ttft_sorted: list[float] = []
        self.total_sorted: list[float] = []
        self._total_sum = 0.0
        self._speed_sum = 0.0
        self._speed_count = 0
        # 到达口径独立累计，不改动完成样本。每个流在每窗只贡献一个最新速度。
        self.live_output_tokens = 0
        self.live_ttft_sorted: list[float] = []
        self.live_speed_sum = 0.0
        self.live_speed_count = 0
        # 失败按 (错误类别, HTTP 状态) 分桶：计数 + 该桶最近一条错误摘要
        self.failure_counts: dict[tuple[str, int | None], int] = {}
        self.failure_details: dict[tuple[str, int | None], str | None] = {}

    def add(self, sample: RequestSample) -> None:
        """纳入一个已结束的样本：计数 / 延时 / 失败分桶 / 完成口径的用量。

        ``requests`` 只数成功与失败，已取消的不算：停止时被取消的请求没有测到模型的
        表现，计入会让列表里的「总请求数」比实际发出的有效请求多。产出量的区间分布
        由 :meth:`spread_input` / :meth:`spread_output` 另行入账，这里不动它们。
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
            self._input_at_completion += sample.input_tokens
            self.input_tokens_known += 1
        if sample.output_tokens is not None:
            self._output_at_completion += sample.output_tokens
            self.output_tokens_known += 1
        if sample.cached_tokens is not None:
            self._cached_at_completion += sample.cached_tokens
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

    def spread_input(self, *, input_tokens: int = 0, cached_tokens: int = 0) -> None:
        """输入 / 缓存 token 记进派发窗（引擎 prefill 时消费，不随完成押后）。"""
        self.input_tokens += input_tokens
        self.cached_tokens += cached_tokens

    def spread_output(self, tokens: float) -> None:
        """输出 token 按 decode 区间摊进各窗的累加入口（份额可为小数）。"""
        self.output_tokens += tokens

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


def interval_stats(
    acc: SampleAccumulator,
    *,
    window_seconds: float | None,
) -> IntervalStats:
    """由累积量算一个时间窗口的统计。

    ``window_seconds`` 是该窗的真实秒数（尾窗不是整窗），给出时才算输出吞吐。
    产出量三态：有已计量的量（完成已知或摊入）→ 合计；成功过但该侧用量全未知且无
    摊入 → None（真未知：请求成功了但上游没报 usage，这才是「不产出假零」要防的
    场景）；没成功过 → 0（引擎该窗没有已计量产出，0 是事实）。均值 / 百分位 /
    成功率等完成口径的统计量照旧：没有样本就是 None。
    """
    # 产出量三态按「有没有成功过」判：成功过且该侧用量全未知 → None（真未知：请求
    # 成功了但上游没报 usage，这才是「不产出假零」要防的场景）；没有成功过（空窗 /
    # 全失败 / 全取消）→ 真零（引擎该窗没有已计量产出，0 是事实）。
    # 派发摊入的输入不经过 known 计数（它不是「完成口径」的用量），判 None 前先看
    # 有没有摊入量：有就出数，别把已入账的量藏成 None
    if acc.succeeded > 0 and acc.input_tokens_known == 0 and acc.input_tokens == 0:
        input_total: int | None = None
    else:
        input_total = int(acc.input_tokens)
    if acc.succeeded > 0 and acc.output_tokens_known == 0 and acc.output_tokens == 0:
        output_total: int | None = None
    else:
        output_total = int(acc.output_tokens)
    return IntervalStats(
        requests=acc.requests,
        succeeded=acc.succeeded,
        failed=acc.failed,
        cancelled=acc.cancelled,
        input_tokens=input_total,
        output_tokens=output_total,
        live_output_tokens=acc.live_output_tokens,
        live_ttft_ms=_percentiles(acc.live_ttft_sorted),
        live_avg_generation_speed=_ratio(acc.live_speed_sum, acc.live_speed_count),
        input_tokens_known=acc.input_tokens_known,
        output_tokens_known=acc.output_tokens_known,
        usage_estimated=acc.usage_estimated,
        # 每请求均值是完成口径：分子用「完成时刻合计」不摊分——摊分份额会把还没到完成
        # 时刻的请求的平均值算错
        avg_input_tokens=_ratio(acc._input_at_completion, acc.input_tokens_known),
        avg_output_tokens=_ratio(acc._output_at_completion, acc.output_tokens_known),
        ttft_ms=_percentiles(acc.ttft_sorted),
        avg_generation_speed=_ratio(acc._speed_sum, acc._speed_count),
        output_throughput=_ratio(output_total, window_seconds) if output_total is not None else None,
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
        self._open_tail: int | None = None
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

    def stream_tokens(self, offset_ms: float, tokens: int) -> SampleAccumulator:
        """实时层：一段内容增量到达（执行器已在驱动里按字符折算好）。

        到达即入账到到达时刻所在窗，窗口关闭后不再改动该窗的值（不回填），前端
        增量轮询读到的是定稿值。失败 / 取消的请求在结束前到达的部分照常计入。
        """
        acc = self._ensure_window(self.window_index(offset_ms))
        acc.live_output_tokens += tokens
        self.total.live_output_tokens += tokens
        return acc

    def stream_observer(self, sample: RequestSample) -> Callable[[float, int], None]:
        """每个流独立的回调。只保留该请求上一次贡献的速度，随请求结束释放。"""
        first_ms: float | None = None
        tokens_seen = 0
        previous_window: SampleAccumulator | None = None
        previous_speed = 0.0

        def observe(offset_ms: float, tokens: int) -> None:
            nonlocal first_ms, tokens_seen, previous_window, previous_speed
            acc = self.stream_tokens(offset_ms, tokens)
            tokens_seen += tokens
            if first_ms is None:
                first_ms = offset_ms
                ttft = first_ms - sample.dispatch_ms
                insort(acc.live_ttft_sorted, ttft)
                insort(self.total.live_ttft_sorted, ttft)
            if tokens_seen < 2 or offset_ms <= first_ms:
                return
            speed = (tokens_seen - 1) * 1000.0 / (offset_ms - first_ms)
            # 同窗替换、跨窗新增。按片求平均会给出片频繁的请求更高权重。
            if previous_window is acc:
                acc.live_speed_sum -= previous_speed
            else:
                acc.live_speed_count += 1
            acc.live_speed_sum += speed
            previous_window, previous_speed = acc, speed

        return observe

    def record(self, sample: RequestSample) -> None:
        """纳入一个已结束的样本：计数 / 延时归结束窗，产出量按区间分布入账。

        输出 token 摊到 decode 区间 ``[first_content_ms, end_ms]``（引擎在解码段
        近似匀速发射，按重叠时长比例线性摊分）；输入 / 缓存 token 记在派发窗
        （prefill 时消费）。非流式没有首内容时刻，输出整笔记结束窗——其响应本来
        就是末端一次到达。失败 / 取消不摊（用量只记成功请求）。
        """
        self.total.add(sample)
        if sample.status == SUCCEEDED and sample.gateway_request_id:
            self._succeeded_request_ids.append(sample.gateway_request_id)
        index = self.window_index(sample.end_ms)
        self._ensure_window(index).add(sample)
        if sample.status != SUCCEEDED:
            return
        dispatch_index = self.window_index(sample.dispatch_ms)
        self._ensure_window(dispatch_index).spread_input(
            input_tokens=sample.input_tokens or 0,
            cached_tokens=sample.cached_tokens or 0,
        )
        self.total.spread_input(input_tokens=sample.input_tokens or 0, cached_tokens=sample.cached_tokens or 0)
        # 摊分回写的是「已经随落库发出过」的窗口（长请求完成时它早已关闭）：值变了
        # revision 必须跟着 +1，否则前端按 (sequence, revision) 判变更会把整段重拉
        # 带回的修正值当「无变化」丢掉。尾窗下次读出还会再 +1，多加无害
        self._bump_revision(dispatch_index)
        output_tokens = sample.output_tokens
        if output_tokens is None:
            return
        decode_start = sample.first_content_ms
        if decode_start is None or decode_start >= sample.end_ms:
            # 非流式或零长度区间：没有中间时刻可摊，整笔记结束窗
            self._windows[index].spread_output(float(output_tokens))
            self.total.spread_output(float(output_tokens))
            self._bump_revision(index)
            return
        self._spread_decode(decode_start, sample.end_ms, float(output_tokens))

    def _bump_revision(self, index: int) -> None:
        """让一个被回写改值的窗口 revision +1（变更检测靠它识别已关闭窗的补数）。"""
        self._window_revisions[index] = self._window_revisions.get(index, 0) + 1

    def _spread_decode(self, decode_start: float, end_ms: float, tokens: float) -> None:
        """把 ``tokens`` 按重叠时长比例线性摊到 ``[decode_start, end_ms]`` 覆盖的各窗。

        逐窗取「窗与 decode 区间的重叠时长 ÷ 区间总时长」的份额。摊分是 float 累加、
        读出时向下取整：各窗只少不多报，与全程汇总的缺口每窗至多 1 token（份额不足
        1 token 的窗显示 0）。全程累加器拿全额（精确）。
        """
        span = end_ms - decode_start
        index = self.window_index(decode_start)
        last = self.window_index(end_ms)
        while index <= last:
            window_start, grid_end = self._window_bounds(index)
            overlap_start = max(window_start, decode_start)
            overlap_end = min(grid_end, end_ms)
            if overlap_end > overlap_start:
                share = tokens * (overlap_end - overlap_start) / span
                self._ensure_window(index).spread_output(share)
                self._bump_revision(index)
            index += 1
        self.total.spread_output(tokens)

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
        上次未满的尾窗转为整窗时也要递增 revision，否则前端会沿用上次轮询时的
        终点和指标。封窗后只有成功请求回填用量时才再变更版本。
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
        if self._open_tail is not None and self._open_tail != last_index:
            self._bump_revision(self._open_tail)
        self._bump_revision(last_index)
        self._open_tail = last_index if now_ms < self._window_bounds(last_index)[1] else None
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
            cached_tokens=int(self.total.cached_tokens) if self.total.cached_tokens_known else None,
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
            live_ttft_ms=stats.live_ttft_ms,
            live_output_tokens=stats.live_output_tokens,
            ttft_ms=stats.ttft_ms,
            avg_generation_speed=stats.avg_generation_speed,
            output_throughput=_ratio(stats.output_tokens, elapsed_seconds) if stats.output_tokens is not None else None,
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
