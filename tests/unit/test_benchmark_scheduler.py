"""调度器（假驱动）：维持目标并发 / 补位 / 阶段切换 / 排空 / 停止。"""

from __future__ import annotations

import asyncio
import time

import pytest

from llmpod.apps.manager.benchmark.contract import RequestSample
from llmpod.apps.manager.benchmark.scheduler import (
    FixedSchedule,
    RampSchedule,
    RunCounters,
    run_closed_loop,
)
from llmpod.apps.manager.benchmark.stats import CANCELLED, FAILED, SUCCEEDED, RunCollector


class FakeDriver:
    """按序号决定每个请求耗时与结果的假驱动。记录「同一时刻的在途数」峰值。"""

    def __init__(self, *, latency: float, fail_every: int = 0, latency_of=None):
        self.latency = latency
        self.fail_every = fail_every
        self.latency_of = latency_of
        self.active = 0
        self.peak_active = 0
        self.dispatched: list[float] = []
        self.hang = False  # True：请求永不返回（用来测停止）

    async def send(self, index: int, sample: RequestSample) -> None:
        started = time.monotonic()
        self.dispatched.append(started)
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            latency = self.latency_of(index) if self.latency_of else self.latency
            if self.hang:
                await asyncio.Event().wait()
            await asyncio.sleep(latency)
            if self.fail_every and (index + 1) % self.fail_every == 0:
                sample.status = FAILED
                sample.error_kind = "http_status"
                sample.http_status = 504
            else:
                sample.status = SUCCEEDED
                sample.first_content_ms = sample.dispatch_ms + latency * 500
                sample.last_content_ms = sample.dispatch_ms + latency * 800
                sample.output_tokens = 10
        except asyncio.CancelledError:
            sample.status = CANCELLED
            raise
        finally:
            self.active -= 1
            sample.end_ms = sample.dispatch_ms + (time.monotonic() - started) * 1000


def _clock():
    origin = time.monotonic()
    return lambda: (time.monotonic() - origin) * 1000.0


async def _run(schedule, driver, **kwargs):
    collector = RunCollector(window_ms=schedule.window_ms(), boundaries_ms=schedule.boundaries_ms())
    counters = RunCounters()
    now_ms = _clock()
    await run_closed_loop(schedule, send=driver.send, collector=collector, now_ms=now_ms, counters=counters)
    return collector, counters


async def _run_on_fake_clock(schedule, *, until_ms: float):
    """用假时钟跑完一张时间表（每个请求瞬间完成），返回截至 ``until_ms`` 的时间窗口。

    真实时钟跑不了几十秒的计划；窗口标注这类只取决于「时刻」的行为用假时钟验证。
    """
    clock = {"t": 0.0}
    collector = RunCollector(window_ms=schedule.window_ms(), boundaries_ms=schedule.boundaries_ms())

    async def send(index: int, sample: RequestSample) -> None:
        sample.status = SUCCEEDED
        sample.end_ms = clock["t"]

    task = asyncio.ensure_future(run_closed_loop(schedule, send=send, collector=collector, now_ms=lambda: clock["t"]))
    while not task.done():
        clock["t"] += 1_000.0
        await asyncio.sleep(0)
    await task
    return collector.timeline(until_ms)


class TestFixedConcurrency:
    async def test_holds_target_concurrency(self):
        """在途数恒等于目标并发：一个结束立即补位，既不满仓也不空转。"""
        driver = FakeDriver(latency=0.03)
        collector, counters = await _run(FixedSchedule(concurrency=4, duration_seconds=0.6), driver)
        assert driver.peak_active == 4
        assert counters.inflight == 0
        # 0.6 秒内每个槽位约完成 20 个请求，4 个槽位 → 80 上下；允许调度抖动
        assert 60 <= counters.dispatched <= 95
        assert counters.finished == counters.dispatched

    async def test_concurrency_one_is_strictly_serial(self):
        driver = FakeDriver(latency=0.01)
        await _run(FixedSchedule(concurrency=1, duration_seconds=0.2), driver)
        assert driver.peak_active == 1

    async def test_slow_responses_do_not_pile_up(self):
        """响应变慢时在途数不堆积——这正是闭环并发与固定速率发射器的区别。"""
        driver = FakeDriver(latency=5.0)
        collector, counters = await _run(FixedSchedule(concurrency=3, duration_seconds=0.2), driver)
        assert driver.peak_active == 3
        assert counters.dispatched == 3  # 慢请求占着槽位，不会多派

    async def test_stops_dispatching_after_plan_and_drains(self):
        """计划时间到即停止派发；在途请求跑完（排空），实际时长含尾部。"""
        driver = FakeDriver(latency=0.25)
        collector, counters = await _run(FixedSchedule(concurrency=2, duration_seconds=0.6), driver)
        last_dispatch = max(driver.dispatched)
        first_dispatch = min(driver.dispatched)
        # 最后一次派发不晚于计划结束（留调度抖动余量）
        assert last_dispatch - first_dispatch <= 0.6 + 0.05
        assert counters.inflight == 0
        summary = collector.summary(elapsed_ms=2000, inflight=0)
        assert summary.succeeded == counters.dispatched

    async def test_failures_free_slot_for_next_request(self):
        driver = FakeDriver(latency=0.01, fail_every=2)
        collector, counters = await _run(FixedSchedule(concurrency=2, duration_seconds=0.15), driver)
        summary = collector.summary(elapsed_ms=500, inflight=0)
        assert summary.failed > 0 and summary.succeeded > 0
        assert summary.succeeded + summary.failed == counters.dispatched


class TestRampSchedule:
    def test_stage_sequence_follows_boundaries(self):
        schedule = RampSchedule(stage_concurrencies=[4, 10, 16, 17], stage_seconds=30)
        assert schedule.stage_at(0).concurrency == 4
        assert schedule.stage_at(29_999).concurrency == 4
        assert schedule.stage_at(30_000).concurrency == 10
        assert schedule.stage_at(30_000).index == 1
        assert schedule.stage_at(119_999).concurrency == 17
        assert schedule.stage_at(120_000) is None
        assert schedule.boundaries_ms() == [30_000, 60_000, 90_000, 120_000]

    def test_single_stage(self):
        schedule = RampSchedule(stage_concurrencies=[8], stage_seconds=5)
        assert schedule.stage_at(4999).concurrency == 8
        assert schedule.stage_at(5000) is None

    def test_requires_at_least_one_stage(self):
        with pytest.raises(ValueError):
            RampSchedule(stage_concurrencies=[], stage_seconds=1)

    async def test_concurrency_rises_only_by_adding_requests(self):
        """阶段切换只抬高目标并发、只新增派发，不取消上一阶段在途的请求。"""
        # 每个请求 0.12 秒；阶段 0.1 秒一换：切到下一阶段时上一阶段的请求还在途
        driver = FakeDriver(latency=0.12)
        collector, counters = await _run(RampSchedule(stage_concurrencies=[2, 4, 6], stage_seconds=0.1), driver)
        summary = collector.summary(elapsed_ms=2000, inflight=0)
        assert summary.cancelled == 0  # 没有请求因阶段切换被取消
        assert driver.peak_active == 6  # 峰值在最后一个阶段达到 6，且不超
        assert summary.succeeded == counters.dispatched

    async def test_stage_index_reaches_samples_and_windows(self):
        """样本带着发起阶段；窗口带阶段序号与该阶段目标并发。"""
        driver = FakeDriver(latency=0.01)
        collector, counters = await _run(RampSchedule(stage_concurrencies=[1, 3], stage_seconds=0.1), driver)
        timeline = collector.timeline(250)
        assert [w.stage_index for w in timeline] == [0, 1, None]
        assert [w.target_concurrency for w in timeline] == [1, 3, None]
        assert timeline[0].stats.requests > 0 and timeline[1].stats.requests > 0
        assert timeline[1].active_conversations_peak == 3

    async def test_ramp_stage_is_one_window_however_long(self):
        """阶梯的一个阶段就是一个窗口（不按 10 秒再切），排空期另起一窗、无目标并发。"""
        # 每阶段 20 秒；假时钟每 1 秒走一步
        rows = await _run_on_fake_clock(RampSchedule(stage_concurrencies=[2, 4], stage_seconds=20), until_ms=45_000)
        assert [(w.start_ms, w.end_ms, w.stage_index, w.target_concurrency) for w in rows] == [
            (0, 20_000, 0, 2),
            (20_000, 40_000, 1, 4),
            (40_000, 45_000, None, None),  # 排空期：已无目标并发
        ]


class TestFixedConcurrencyWindows:
    """固定并发全程是同一个阶段（序号恒为空），窗口的目标并发不能因此漏标。"""

    async def test_every_window_carries_target_concurrency(self):
        rows = await _run_on_fake_clock(FixedSchedule(concurrency=8, duration_seconds=30), until_ms=40_000)
        assert [(w.start_ms, w.target_concurrency) for w in rows] == [
            (0, 8),
            (10_000, 8),
            (20_000, 8),
            (30_000, None),  # 排空期：已无目标并发
        ]
        assert all(w.stage_index is None for w in rows)
        assert all(w.stats.requests > 0 for w in rows[:3])


class TestStop:
    async def test_stop_cancels_inflight_as_cancelled_not_failed(self):
        """用户停止：在途请求记「已取消」不记失败，已完成的样本照常保留。"""
        driver = FakeDriver(latency=0.01)
        collector = RunCollector(window_ms=10_000)
        counters = RunCounters()
        loop = asyncio.ensure_future(
            run_closed_loop(
                FixedSchedule(concurrency=4, duration_seconds=5),
                send=driver.send,
                collector=collector,
                now_ms=_clock(),
                counters=counters,
            )
        )
        await asyncio.sleep(0.1)  # 跑一会儿，攒下已完成的样本
        driver.hang = True  # 之后的请求挂住不返回
        await asyncio.sleep(0.05)
        completed_before = counters.finished
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop
        summary = collector.summary(elapsed_ms=300, inflight=counters.inflight)
        assert summary.cancelled == 4  # 目标并发 4，全在途 → 全部取消
        assert summary.failed == 0
        assert summary.succeeded == completed_before
        assert counters.inflight == 0  # 收尾跑完，在途归零

    async def test_cancelled_requests_do_not_enter_success_rate(self):
        driver = FakeDriver(latency=0.01)
        collector = RunCollector(window_ms=10_000)
        counters = RunCounters()
        loop = asyncio.ensure_future(
            run_closed_loop(
                FixedSchedule(concurrency=1, duration_seconds=5),
                send=driver.send,
                collector=collector,
                now_ms=_clock(),
                counters=counters,
            )
        )
        await asyncio.sleep(0.05)
        driver.hang = True
        await asyncio.sleep(0.05)
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop
        summary = collector.summary(elapsed_ms=200, inflight=0)
        assert summary.cancelled == 1
        assert summary.success_rate == 1.0  # 取消不入分母


class TestUnexpectedDriverError:
    async def test_unexpected_exception_becomes_failed_sample_not_crash(self):
        """驱动抛了不该抛的异常：记一条失败样本，调度继续，不拖垮整个 run。"""

        class Broken(FakeDriver):
            async def send(self, index: int, sample: RequestSample) -> None:
                if index == 3:
                    raise RuntimeError("bug in executor")
                await super().send(index, sample)

        driver = Broken(latency=0.005)
        collector, counters = await _run(FixedSchedule(concurrency=2, duration_seconds=0.08), driver)
        summary = collector.summary(elapsed_ms=300, inflight=0)
        assert summary.failed == 1
        assert summary.failures[0].error_kind == "executor_error"
        assert summary.succeeded == counters.dispatched - 1


class TestCounters:
    async def test_dispatched_equals_finished_plus_inflight(self):
        driver = FakeDriver(latency=0.02)
        _collector, counters = await _run(FixedSchedule(concurrency=3, duration_seconds=0.1), driver)
        assert counters.dispatched == counters.finished
        assert counters.inflight == 0
