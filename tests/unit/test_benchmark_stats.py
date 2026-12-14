"""基准测试统计：百分位 / 窗口归属 / 全程汇总 / 计数恒等式 / 落点分布。"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.benchmark.contract import RequestSample
from llmpod.apps.manager.benchmark.stats import (
    CANCELLED,
    FAILED,
    SUCCEEDED,
    RunCollector,
    SampleAccumulator,
    generation_speed,
    interval_stats,
    landing_summary,
)

WINDOW = 10_000  # 10 秒窗


def _ok(
    end_ms: float,
    *,
    ttft_ms: float | None = 100.0,
    output_tokens: int | None = 32,
    input_tokens: int | None = 1000,
    request_id: str | None = None,
    start_ms: float = 0.0,
) -> RequestSample:
    """一个流式成功样本：在 start_ms 派发、end_ms 结束、首内容在其间。"""
    first = None if ttft_ms is None else start_ms + ttft_ms
    return RequestSample(
        request_uid=f"r{end_ms}-{start_ms}",
        status=SUCCEEDED,
        dispatch_ms=start_ms,
        first_content_ms=first,
        last_content_ms=end_ms if first is not None else None,
        end_ms=end_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        usage_source="protocol",
        gateway_request_id=request_id,
    )


def _fail(end_ms: float, *, error_kind: str = "http_status", http_status: int | None = 504, start_ms: float = 0.0):
    return RequestSample(
        request_uid=f"f{end_ms}",
        status=FAILED,
        error_kind=error_kind,
        http_status=http_status,
        error_detail=f"boom {http_status}",
        dispatch_ms=start_ms,
        end_ms=end_ms,
    )


def _cancelled(end_ms: float, *, start_ms: float = 0.0):
    return RequestSample(
        request_uid=f"c{end_ms}",
        status=CANCELLED,
        dispatch_ms=start_ms,
        end_ms=end_ms,
    )


def _window0(collector: RunCollector, now_ms: float = 20_000.0):
    """读第 0 窗的统计：样本都结束在前 10 秒时即第 0 窗。"""
    return collector.timeline(now_ms)[0].stats


class TestGenerationSpeed:
    """平均生成速度的分子分母口径。"""

    def test_two_tokens_one_interval(self):
        sample = _ok(2000.0, ttft_ms=1000.0, output_tokens=2)
        # 首内容 1000ms、末内容 2000ms，1 个间隔 → (2-1)/1s = 1 tok/s
        assert generation_speed(sample) == pytest.approx(1.0)

    def test_single_token_has_no_speed(self):
        assert generation_speed(_ok(2000.0, ttft_ms=1000.0, output_tokens=1)) is None

    def test_zero_output_has_no_speed(self):
        assert generation_speed(_ok(2000.0, ttft_ms=1000.0, output_tokens=0)) is None

    def test_missing_usage_has_no_speed(self):
        assert generation_speed(_ok(2000.0, ttft_ms=1000.0, output_tokens=None)) is None

    def test_non_streaming_has_no_speed(self):
        """非流式没有内容到达时刻：无速度，也不崩。"""
        assert generation_speed(_ok(2000.0, ttft_ms=None, output_tokens=50)) is None

    def test_failed_has_no_speed(self):
        assert generation_speed(_fail(2000.0)) is None


class TestIntervalStatsNulls:
    """产出量三态：真零 / None（真未知）/ 实测；延时类不可测仍是 None。"""

    def test_empty_window(self):
        stats = interval_stats(SampleAccumulator(), window_seconds=10.0)
        assert stats.requests == 0
        assert stats.ttft_ms.p50 is None
        assert stats.avg_generation_speed is None
        assert stats.mean_total_ms is None
        assert stats.success_rate is None
        # 产出量口径：引擎该窗没有已计量产出 → 真零（不是 None），线图不再断
        assert stats.input_tokens == 0 and stats.output_tokens == 0
        assert stats.output_throughput == 0.0
        # 计数类字段是真实的 0，不是 None
        assert stats.succeeded == 0 and stats.failed == 0

    def test_non_streaming_has_no_ttft_but_has_total(self):
        """非流式：无 TTFT 与生成速度；输出没有中间时刻可摊，整笔记结束窗。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(2500.0, ttft_ms=None, output_tokens=40))
        stats = _window0(collector)
        assert stats.ttft_ms.p95 is None
        assert stats.mean_total_ms == pytest.approx(2500.0)
        assert stats.avg_generation_speed is None
        assert stats.output_throughput == pytest.approx(4.0)

    def test_missing_usage_not_counted_as_zero_tokens(self):
        """usage 缺失的样本不拉低平均值，也不把总量算成 0。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0, output_tokens=100, input_tokens=1000))
        collector.record(_ok(2000.0, output_tokens=None, input_tokens=None))
        stats = _window0(collector)
        assert stats.output_tokens_known == 1
        assert stats.input_tokens_known == 1
        assert stats.output_tokens == 100
        assert stats.avg_output_tokens == pytest.approx(100.0)

    def test_all_usage_missing_gives_none_totals(self):
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0, output_tokens=None, input_tokens=None))
        stats = _window0(collector)
        assert stats.output_tokens is None
        assert stats.output_throughput is None

    def test_failed_only_window_has_zero_tokens(self):
        """整窗只有失败请求（如全超时窗）：产出量是真零，不是 None。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_fail(1000.0))
        stats = _window0(collector)
        assert stats.failed == 1
        assert stats.output_tokens == 0
        assert stats.input_tokens == 0


class TestCountIdentity:
    """started = succeeded + failed + cancelled + inflight；成功率分母不含取消。"""

    def test_success_rate_excludes_cancelled(self):
        acc = SampleAccumulator()
        acc.add(_ok(1000.0))
        acc.add(_ok(2000.0))
        acc.add(_fail(3000.0))
        acc.add(_cancelled(4000.0))
        stats = interval_stats(acc, window_seconds=10.0)
        assert stats.succeeded == 2
        assert stats.failed == 1
        assert stats.cancelled == 1
        # requests 只数成功与失败；取消的只进 cancelled
        assert stats.requests == 3
        assert stats.requests == stats.succeeded + stats.failed
        assert stats.success_rate == pytest.approx(2 / 3)

    def test_requests_excludes_cancelled_in_summary(self):
        """列表的「总请求数」读全程汇总的 requests，被停止取消的请求不计入。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.session_started(0)
        collector.session_started(0)
        collector.record(_ok(100.0))
        collector.record(_cancelled(200.0))
        summary = collector.summary(elapsed_ms=20_000.0, inflight=0)
        assert summary.succeeded == 1
        assert summary.cancelled == 1
        assert summary.requests == 1

    def test_window_with_only_cancelled_has_zero_tokens(self):
        """整窗只有被取消的请求时：延时类指标为 None，产出量为真零（引擎没吐）。"""
        acc = SampleAccumulator()
        acc.add(_cancelled(1000.0))
        stats = interval_stats(acc, window_seconds=10.0)
        assert stats.requests == 0
        assert stats.cancelled == 1
        assert stats.output_tokens == 0
        assert stats.output_throughput == 0.0
        assert stats.ttft_ms.p50 is None

    def test_failed_tokens_not_in_totals(self):
        """token 用量只累加成功请求：失败样本带的用量不入产出量。"""
        sample = _fail(1000.0)
        sample.input_tokens = 9999
        sample.output_tokens = 9999
        collector = RunCollector(window_ms=WINDOW)
        collector.record(sample)
        stats = _window0(collector)
        assert stats.input_tokens == 0 and stats.output_tokens == 0
        assert stats.input_tokens_known == 0
        assert stats.output_tokens_known == 0

    def test_summary_inflight_comes_from_caller(self):
        """在途数由执行器给，不从会话活跃数推。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.session_started(0.0)
        collector.record(_ok(1500.0))
        collector.session_ended(1500.0)
        summary = collector.summary(elapsed_ms=2000.0, inflight=7)
        assert summary.inflight == 7
        assert summary.requests == 1


class TestWindowAttribution:
    """请求按结束时刻归属窗口。"""

    def test_request_ending_in_next_window_belongs_there(self):
        """在第 1 窗派发、第 2 窗结束的请求算第 2 窗的。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(12_000.0, start_ms=8_000.0))
        timeline = collector.timeline(20_000.0)
        assert [w.stats.requests for w in timeline] == [0, 1]
        assert timeline[1].stats.mean_total_ms == pytest.approx(4000.0)

    def test_grid_boundary_is_left_closed(self):
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(10_000.0))
        timeline = collector.timeline(20_000.0)
        assert timeline[0].stats.requests == 0
        assert timeline[1].stats.requests == 1

    def test_tail_window_uses_real_length(self):
        """尾窗按真实长度算：18 秒处定稿，尾窗是 10–18 秒而不是 10–20 秒。

        产出量按 decode 区间摊分：TTFT 100ms、18 秒结束的请求把产出摊到 [0.1, 18]，
        尾窗 [10, 18] 拿到 80 × 8/17.9 ≈ 35.75，除以真实 8 秒。
        """
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(18_000.0, output_tokens=80))
        timeline = collector.timeline(18_000.0)
        tail = timeline[-1]
        assert (tail.start_ms, tail.end_ms) == (10_000, 18_000)
        # decode 区间 [100, 18000]：尾窗 [10, 18] 重叠 8000ms，份额 80 × 8/17.9（取整 35）
        assert tail.stats.output_tokens == pytest.approx(80 * 8000.0 / 17900, abs=1)
        assert tail.stats.output_throughput == pytest.approx(35 / 8.0, abs=0.1)

    def test_empty_windows_are_kept(self):
        """没有样本结束的窗口照样输出，时间轴才连续。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0))
        timeline = collector.timeline(30_000.0)
        assert len(timeline) == 3
        assert [w.stats.requests for w in timeline] == [1, 0, 0]
        # 空窗的产出量是真零不是 None：吞吐线在无完成区间连续画 0，不再断开
        assert timeline[1].stats.output_throughput == 0.0

    def test_revision_advances_for_tail_and_amendments(self):
        """尾窗每次读出 +1；已关闭窗读出不再变，但被摊分回写改值时必须 +1。

        (sequence, revision) 是前端合并增量的变更检测依据：长请求完成后把份额补进
        早已关闭的窗口，值变了版本号不跟上，整段重拉带回的修正会被当「无变化」丢弃。
        """
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0))
        first = collector.timeline(5000.0)
        again = collector.timeline(8000.0)
        assert again[0].revision == first[0].revision + 1
        later = collector.timeline(15_000.0)
        # 第 0 窗已关闭：单纯读出不再加 revision；第 1 窗成为新尾窗
        closed_revision = later[0].revision
        assert later[1].revision >= 1
        # 一个跨到第 2 窗才完成的长请求：回写第 0 窗的份额 → revision 前进
        collector.record(_ok(25_000.0, output_tokens=300, ttft_ms=100.0, start_ms=0.0))
        amended = collector.timeline(25_000.0)
        assert amended[0].revision > closed_revision
        assert amended[0].stats.output_tokens > later[0].stats.output_tokens

    def test_amended_closed_window_revision_only_moves_with_value(self):
        """失败样本不改任何窗口的值，也不动 revision。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0))
        closed = collector.timeline(15_000.0)[0]
        collector.record(_fail(20_000.0))
        after = collector.timeline(25_000.0)[0]
        assert after.revision == closed.revision

    @pytest.mark.parametrize("now", [0.0, 1.0, 9999.0])
    def test_time_before_first_boundary_is_single_window(self, now):
        collector = RunCollector(window_ms=WINDOW)
        timeline = collector.timeline(now)
        assert len(timeline) == 1
        assert timeline[0].end_ms == int(now)

    def test_now_exactly_on_boundary_closes_that_window(self):
        """此刻恰好在边界上：刚关上的那一窗是尾窗，不多出长度为 0 的窗口。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0))
        timeline = collector.timeline(20_000.0)
        assert len(timeline) == 2
        assert timeline[-1].end_ms == 20_000
        assert timeline[-1].start_ms == 10_000

    def test_now_exactly_on_stage_boundary(self):
        collector = RunCollector(window_ms=WINDOW, boundaries_ms=[30_000, 60_000])
        timeline = collector.timeline(60_000.0)
        assert len(timeline) == 2
        assert (timeline[-1].start_ms, timeline[-1].end_ms) == (30_000, 60_000)

    def test_now_on_drain_boundary_after_stages(self):
        """阶梯结束后的排空期也按网格切，边界上的规则一致。"""
        collector = RunCollector(window_ms=WINDOW, boundaries_ms=[30_000])
        timeline = collector.timeline(40_000.0)
        assert [(w.start_ms, w.end_ms) for w in timeline] == [(0, 30_000), (30_000, 40_000)]

    def test_tail_is_never_zero_length(self):
        """时间一旦开始推进，任何时刻读出的尾窗长度都为正，且不越过网格边界。

        now=0 是唯一例外：它是时间起点，还没有任何时间流逝，尾窗 [0, 0) 长度为 0
        是事实而非缺陷（见 test_time_before_first_boundary_is_single_window）。
        """
        collector = RunCollector(window_ms=WINDOW, boundaries_ms=[25_000, 41_000])
        for now in (0.001, 100.0, 25_000.0, 25_001.0, 41_000.0, 50_000.0, 50_001.0, 90_000.0):
            timeline = collector.timeline(float(now))
            tail = timeline[-1]
            assert tail.end_ms > tail.start_ms, f"now={now} 的尾窗长度为 0"
            start, grid_end = collector._window_bounds(tail.sequence)
            assert start == tail.start_ms and tail.end_ms <= grid_end

    def test_revision_never_goes_back(self):
        collector = RunCollector(window_ms=WINDOW)
        seen: dict[int, int] = {}
        for now in range(0, 45_000, 1500):
            for window in collector.timeline(float(now)):
                previous = seen.get(window.sequence)
                if previous is not None:
                    assert window.revision >= previous
                seen[window.sequence] = window.revision


class TestUsageSpread:
    """产出量按区间分布：输出摊 decode 区间、输入记派发窗、全程全额对账。"""

    def test_output_spreads_across_flight_windows(self):
        """0.1 秒首内容、25 秒结束的请求：产出按重叠时长摊进 [0,10) / [10,20) / [20,25)。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(25_000.0, output_tokens=900, ttft_ms=100.0))
        timeline = collector.timeline(25_000.0)
        # decode 区间 [100, 25000] 长 24900ms：三窗各拿 9900 / 10000 / 5000 的比例
        shares = [w.stats.output_tokens for w in timeline]
        assert shares[0] == pytest.approx(900 * 9900 / 24900, abs=1)
        assert shares[1] == pytest.approx(900 * 10000 / 24900, abs=1)
        assert shares[2] == pytest.approx(900 * 5000 / 24900, abs=1)
        # 对账：各窗之和 == 全程汇总（取整差 ±1 token 内）
        assert sum(shares) == pytest.approx(900, abs=2)
        assert collector.summary(elapsed_ms=25_000.0, inflight=0).output_tokens == 900

    def test_input_goes_to_dispatch_window(self):
        """第 0 窗派发、第 2 窗结束：输入记第 0 窗（prefill 时消费），不押后到完成窗。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(25_000.0, input_tokens=1000, ttft_ms=100.0))
        timeline = collector.timeline(25_000.0)
        assert timeline[0].stats.input_tokens == 1000
        assert timeline[1].stats.input_tokens == 0
        assert timeline[2].stats.input_tokens == 0
        # 完成窗只记完成口径的量
        assert timeline[2].stats.requests == 1
        assert timeline[2].stats.avg_input_tokens == pytest.approx(1000.0)

    def test_staircase_windows_spread_by_real_bounds(self):
        """阶梯的阶段窗不等长：摊分按各窗真实边界取重叠。"""
        collector = RunCollector(window_ms=WINDOW, boundaries_ms=[30_000])
        # decode 区间 [0, 45_000]：阶段窗 [0,30_000) + 排空窗 [30,40) [40,45)
        collector.record(_ok(45_000.0, output_tokens=450, ttft_ms=0.0, start_ms=0.0))
        timeline = collector.timeline(45_000.0)
        assert timeline[0].stats.output_tokens == pytest.approx(450 * 30_000 / 45_000, abs=1)
        assert timeline[1].stats.output_tokens == pytest.approx(450 * 10_000 / 45_000, abs=1)
        assert timeline[2].stats.output_tokens == pytest.approx(450 * 5_000 / 45_000, abs=1)

    def test_inflight_requests_fill_early_windows(self):
        """闭环并发完成扎堆时，早期「零完成」窗仍有摊入的产出——曲线不再空窗。"""
        collector = RunCollector(window_ms=WINDOW)
        # 两个同质请求都在 ~30 秒完成（同批派发、同时长）：完成事件都落在第 3 窗
        collector.record(_ok(30_000.0, output_tokens=300, ttft_ms=100.0, start_ms=0.0))
        collector.record(_ok(30_500.0, output_tokens=300, ttft_ms=100.0, start_ms=0.0))
        timeline = collector.timeline(31_000.0)
        requests = [w.stats.requests for w in timeline]
        assert requests == [0, 0, 0, 2]
        # 前三窗没有完成事件，但有摊入的产出，吞吐是数值不是 None
        assert timeline[0].stats.output_tokens > 0
        assert timeline[1].stats.output_tokens > 0
        assert timeline[2].stats.output_tokens > 0
        assert timeline[0].stats.output_throughput > 0

    def test_many_windows_sum_matches_total(self):
        """长飞行请求摊过多窗：各窗向下取整，之和不多报、缺口每窗至多 1 token。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(118_000.0, output_tokens=1200, ttft_ms=1_000.0, start_ms=0.0))
        timeline = collector.timeline(120_000.0)
        assert len(timeline) == 12
        total = sum(w.stats.output_tokens for w in timeline)
        assert 1200 - len(timeline) <= total <= 1200
        assert collector.summary(elapsed_ms=118_000.0, inflight=0).output_tokens == 1200

    def test_tiny_total_spread_wide_truncates_to_zero(self):
        """份额不足 1 token 的窗显示 0（向下取整）：曲线量级在该尺度下本就不可见。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(118_000.0, output_tokens=7, ttft_ms=1_000.0, start_ms=0.0))
        timeline = collector.timeline(120_000.0)
        assert sum(w.stats.output_tokens for w in timeline) == 0
        # 全程汇总仍是精确的 7
        assert collector.summary(elapsed_ms=118_000.0, inflight=0).output_tokens == 7


class TestStreamTokens:
    """实时层：内容增量到达即入账，窗口关闭即定稿不回填。"""

    def test_inflight_streams_are_weighted_once_per_window(self):
        collector = RunCollector(window_ms=WINDOW, boundaries_ms=[10_000, 20_000])
        first = collector.stream_observer(RequestSample(request_uid="a", dispatch_ms=900))
        second = collector.stream_observer(RequestSample(request_uid="b", dispatch_ms=1000))
        first(1000, 1)
        early = collector.timeline(1100)[0].stats
        assert early.live_ttft_ms.p95 == 100
        assert early.live_avg_generation_speed is None
        assert early.ttft_ms.p95 is None and early.success_rate is None
        second(1300, 2)
        first(2000, 10)
        second(2300, 3)
        first(3000, 2)
        partial = collector.timeline(8100)[0]
        assert partial.stats.live_avg_generation_speed == pytest.approx((6 + 4) / 2)
        assert partial.stats.live_ttft_ms.p50 == 100
        assert partial.stats.live_ttft_ms.p95 == 300
        assert partial.stats.requests == 0
        assert partial.stats.output_throughput == 0
        summary = collector.summary(elapsed_ms=8100, inflight=2)
        assert summary.live_output_tokens == 18
        assert summary.live_ttft_ms.p95 == 300
        assert summary.ttft_ms.p95 is None and summary.output_tokens == 0

        first(9000, 4)
        first(11_000, 14)
        closed, tail = collector.timeline(11_100)
        assert closed.end_ms == tail.start_ms == 10_000
        assert closed.revision > partial.revision
        assert closed.stats.live_output_tokens == 22
        assert closed.stats.live_avg_generation_speed == pytest.approx((2 + 4) / 2)
        assert tail.stats.live_ttft_ms.p95 is None
        assert tail.stats.live_avg_generation_speed == pytest.approx(3)
        assert collector.timeline(12_000)[0].revision == closed.revision
        collector.record(_ok(13_000, start_ms=900, ttft_ms=100, output_tokens=121))
        collector.record(_fail(13_100, start_ms=1000))
        final = collector.summary(elapsed_ms=14_000, inflight=0)
        assert final.ttft_ms.p95 == 100 and final.live_ttft_ms.p95 == 300
        assert final.avg_generation_speed == 10 and final.success_rate == 0.5
        assert final.output_tokens == 121 and final.live_output_tokens == 36

    def test_close_without_any_arrivals_advances_revision(self):
        collector = RunCollector(window_ms=WINDOW)
        partial = collector.timeline(8100)[0]
        closed = collector.timeline(10_300)[0]
        assert closed.end_ms == WINDOW and closed.revision > partial.revision
        assert collector.timeline(20_300)[0].revision == closed.revision

    def test_arrivals_land_in_their_window(self):
        collector = RunCollector(window_ms=WINDOW)
        collector.stream_tokens(1_500.0, 12)
        collector.stream_tokens(9_000.0, 8)
        collector.stream_tokens(12_000.0, 30)
        timeline = collector.timeline(15_000.0)
        assert timeline[0].stats.live_output_tokens == 20
        assert timeline[1].stats.live_output_tokens == 30

    def test_closed_window_value_is_final(self):
        """窗 0 关闭后，后续到达只进新窗——已关窗数值不变（append-only，不回填）。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.stream_tokens(1_000.0, 10)
        before = collector.timeline(10_000.0)[0].stats.live_output_tokens
        collector.stream_tokens(11_000.0, 99)
        after = collector.timeline(20_000.0)[0].stats.live_output_tokens
        assert before == 10 and after == 10
        assert collector.timeline(20_000.0)[1].stats.live_output_tokens == 99

    def test_live_layer_independent_of_request_accounting(self):
        """实时层与完成口径互不污染：流过的部分留在实时层，失败样本不影响它。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.stream_tokens(1_000.0, 40)  # 这个请求最后失败了
        failed = _fail(9_000.0)
        collector.record(failed)
        stats = collector.timeline(10_000.0)[0].stats
        assert stats.live_output_tokens == 40
        assert stats.output_tokens == 0  # 失败不摊

    def test_arrival_before_any_sample_creates_window(self):
        """首个增量先于任何样本到达：窗口建立，时间轴不缺。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.stream_tokens(25_000.0, 5)
        timeline = collector.timeline(30_000.0)
        assert len(timeline) == 3
        assert timeline[2].stats.live_output_tokens == 5


class TestWindowBoundariesInverse:
    """window_index 与 _window_bounds 必须互逆——穷举验证，不靠推理。"""

    @pytest.mark.parametrize(
        ("window", "boundaries"),
        [
            (10_000, None),
            (10_000, []),
            (10_000, [30_000]),
            (10_000, [30_000, 60_000, 90_000]),
            (10_000, [5_000, 17_000, 17_500]),
            (7_000, [7_000, 14_000]),
        ],
    )
    def test_every_offset_maps_back_into_its_window(self, window, boundaries):
        collector = RunCollector(window_ms=window, boundaries_ms=boundaries)
        # 逐毫秒扫过前 60 个窗口的范围，外加所有边界两侧
        top = 60 * window
        probes = [float(t) for t in range(0, top, max(window // 20, 1))]
        for b in boundaries or []:
            probes.extend([float(b) - 1, float(b), float(b) + 1])
        for offset in probes:
            index = collector.window_index(offset)
            start, end = collector._window_bounds(index)
            assert start <= offset < end, f"偏移 {offset} 落在窗口 {index} [{start},{end}) 之外"

    def test_windows_are_contiguous_and_non_overlapping(self):
        collector = RunCollector(window_ms=10_000, boundaries_ms=[30_000, 45_000])
        previous_end = 0
        for index in range(12):
            start, end = collector._window_bounds(index)
            assert start == previous_end
            assert end > start
            previous_end = end

    def test_stage_windows_have_their_own_bounds(self):
        """阶梯：前 3 个窗口是阶段（边界不等长），之后是排空期按 10 秒切。"""
        collector = RunCollector(window_ms=10_000, boundaries_ms=[30_000, 60_000, 90_000])
        bounds = [collector._window_bounds(i) for i in range(5)]
        assert bounds[0] == (0, 30_000)
        assert bounds[1] == (30_000, 60_000)
        assert bounds[2] == (60_000, 90_000)
        assert bounds[3] == (90_000, 100_000)
        assert bounds[4] == (100_000, 110_000)


class TestWholeRunPercentiles:
    """全程百分位按全部样本计算，不平均各窗口的百分位。"""

    def test_merged_p95_is_not_average_of_window_p95(self):
        collector = RunCollector(window_ms=WINDOW)
        # 第 0 窗：TTFT 1..20；第 1 窗：TTFT 101..120
        for i in range(1, 21):
            collector.record(_ok(1000.0 + i, ttft_ms=float(i)))
        for i in range(101, 121):
            collector.record(_ok(11_000.0 + i, ttft_ms=float(i)))
        timeline = collector.timeline(20_000.0)
        window_a_p95 = timeline[0].stats.ttft_ms.p95
        window_b_p95 = timeline[1].stats.ttft_ms.p95
        summary = collector.summary(elapsed_ms=20_000.0, inflight=0)
        assert window_a_p95 == 19
        assert window_b_p95 == 119
        assert summary.ttft_ms.p95 == 118
        assert summary.ttft_ms.p95 != pytest.approx((window_a_p95 + window_b_p95) / 2)

    def test_throughput_uses_whole_elapsed_time(self):
        """全程吞吐 = 全程输出 token / 全程实际时长，不是各窗吞吐的平均。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(5000.0, output_tokens=100))  # 第 0 窗 100 token / 10 秒
        collector.record(_ok(25_000.0, output_tokens=100))  # 第 2 窗
        summary = collector.summary(elapsed_ms=25_000.0, inflight=0)
        assert summary.output_throughput == pytest.approx(200 / 25.0)
        assert summary.output_throughput != pytest.approx(10.0)

    def test_peak_conversation_across_windows(self):
        """跨越多个窗口仍在进行的会话，在它经过的每个窗口里都算活跃。"""
        collector = RunCollector(window_ms=WINDOW)
        collector.session_started(5000.0)  # 第 0 窗开始，一直到第 3 窗才结束
        collector.timeline(12_000.0)  # 建立第 1 窗
        collector.timeline(25_000.0)  # 建立第 2 窗
        collector.session_ended(32_000.0)
        timeline = collector.timeline(32_000.0)
        assert [w.active_conversations_peak for w in timeline] == [1, 1, 1, 1]

    def test_peak_within_window(self):
        collector = RunCollector(window_ms=WINDOW)
        collector.session_started(1000.0)
        collector.session_started(2000.0)
        collector.session_started(3000.0)
        collector.session_ended(4000.0)
        collector.session_ended(9000.0)
        collector.session_ended(9500.0)
        timeline = collector.timeline(10_000.0)
        assert timeline[0].active_conversations_peak == 3
        assert collector.summary(elapsed_ms=10_000.0, inflight=0).active_conversations_peak == 3


class TestFailures:
    """失败按类别分桶，便于归因到网关超时、熔断或上游报错。"""

    def test_buckets_sorted_by_count(self):
        acc = SampleAccumulator()
        acc.add(_fail(1000.0, error_kind="timeout", http_status=None))
        acc.add(_fail(2000.0, error_kind="http_status", http_status=504))
        acc.add(_fail(3000.0, error_kind="http_status", http_status=504))
        acc.add(_fail(4000.0, error_kind="http_status", http_status=503))
        acc.add(_fail(5000.0, error_kind="http_status", http_status=503))
        buckets = acc.failure_buckets()
        assert [(b.error_kind, b.http_status, b.count) for b in buckets] == [
            ("http_status", 503, 2),
            ("http_status", 504, 2),
            ("timeout", None, 1),
        ]

    def test_last_detail_keeps_most_recent_and_truncates(self):
        acc = SampleAccumulator()
        acc.add(_fail(1000.0, http_status=500))
        long_sample = _fail(2000.0, http_status=500)
        long_sample.error_detail = "x" * 5000
        acc.add(long_sample)
        buckets = acc.failure_buckets()
        assert buckets[0].count == 2
        assert buckets[0].last_detail is not None
        assert buckets[0].last_detail.startswith("x")
        assert len(buckets[0].last_detail) <= 201

    def test_unknown_error_kind(self):
        acc = SampleAccumulator()
        sample = _fail(1000.0)
        sample.error_kind = None
        acc.add(sample)
        assert acc.failure_buckets()[0].error_kind == "unknown"


class TestLanding:
    """落点分布：按请求号对账，查不到的计入未对账。"""

    def test_groups_by_endpoint(self):
        rows = {
            "a": (1, "部署 A", 0),
            "b": (2, "部署 B", 1),
            "c": (1, "部署 A", 0),
        }
        landing = landing_summary(["a", "b", "c"], rows)
        assert [(e.endpoint_id, e.endpoint_name, e.requests) for e in landing.by_endpoint] == [
            (1, "部署 A", 2),
            (2, "部署 B", 1),
        ]
        assert landing.failover_requests == 1
        assert landing.unmatched_requests == 0

    def test_unmatched_counted_separately(self):
        """网关计量行异步落库，最后一批可能还没写进去——只计未对账，不重试。"""
        landing = landing_summary(["a", "missing"], {"a": (1, "A", 0)})
        assert landing.by_endpoint[0].requests == 1
        assert landing.unmatched_requests == 1

    def test_only_succeeded_ids_are_collected(self):
        collector = RunCollector(window_ms=WINDOW)
        collector.record(_ok(1000.0, request_id="ok1"))
        failed = _fail(2000.0)
        failed.gateway_request_id = "failed1"
        collector.record(failed)
        collector.record(_ok(3000.0, request_id=None))
        assert collector.succeeded_request_ids == ["ok1"]


class TestSummaryFrozenValues:
    """汇总的进度与受限标记原样透传。"""

    def test_progress_and_client_limited(self):
        collector = RunCollector(window_ms=WINDOW)
        summary = collector.summary(elapsed_ms=0.0, inflight=0, progress=57, client_limited=True)
        assert summary.progress == 57
        assert summary.client_limited is True

    def test_empty_run_has_no_fake_numbers(self):
        """一条样本都没有：成功率、百分位、吞吐全是 None，不是 0。"""
        collector = RunCollector(window_ms=WINDOW)
        summary = collector.summary(elapsed_ms=0.0, inflight=0)
        assert summary.requests == 0
        assert summary.success_rate is None
        assert summary.ttft_ms.p50 is None
        assert summary.output_throughput is None
        assert summary.elapsed_seconds == 0.0
        assert summary.failures == []
