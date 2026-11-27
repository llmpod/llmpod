"""Coding Agent 会话池：并发上限 / 补位 / 轮次交错 / 总量 / 停止 / 计数口径。"""

from __future__ import annotations

import asyncio
import gc
import time

import pytest

from llmpod.apps.manager.benchmark import session as ses
from llmpod.apps.manager.benchmark.contract import AgentConfig, CallResult, RequestSample
from llmpod.apps.manager.benchmark.loadgen import LoadGenerator
from llmpod.apps.manager.benchmark.scheduler import SessionCounters, counting_send, run_session_pool
from llmpod.apps.manager.benchmark.stats import CANCELLED, RunCollector


def _clock():
    origin = time.monotonic()
    return lambda: (time.monotonic() - origin) * 1000.0


class FakeSend:
    """假的模型调用：每次调用耗时 ``latency`` 秒；记录调用时的时间与所属会话。"""

    def __init__(self, *, latency: float = 0.0, hang_after: int | None = None) -> None:
        self.latency = latency
        self.hang_after = hang_after  # 全局第 N 次调用之后开始挂住（测停止）
        self.total = 0
        self.active = 0
        self.peak_active = 0
        self.log: list[tuple[float, int, int]] = []  # (时刻, 会话, 这是该会话第几次调用)
        self.per_session: dict[int, int] = {}

    async def __call__(self, messages, tool_choice, sample: RequestSample, result: CallResult) -> None:
        self.total += 1
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        nth = self.per_session.get(sample.session_index, 0)
        self.per_session[sample.session_index] = nth + 1
        self.log.append((time.monotonic(), sample.session_index, nth))
        sample.dispatch_ms = 0.0
        try:
            if self.hang_after is not None and self.total > self.hang_after:
                await asyncio.Event().wait()
            await asyncio.sleep(self.latency)
            sample.status = "succeeded"
            sample.end_ms = 10.0
            sample.first_content_ms = 1.0
            sample.last_content_ms = 9.0
            if isinstance(tool_choice, dict):
                import json

                result.tool_calls.append(
                    type(
                        "T",
                        (),
                        {
                            "id": f"c{sample.session_index}-{nth}",
                            "name": ses.TOOL_NAME,
                            "arguments": json.dumps({"query": "x"}),
                        },
                    )()
                )
            else:
                result.content = "ok"
        except asyncio.CancelledError:
            sample.status = CANCELLED
            raise
        finally:
            self.active -= 1


async def _pool(sessions: int, concurrency: int, send: FakeSend, **config_overrides):
    """跑一个会话池：真会话执行器 + 假发送函数。"""
    config = AgentConfig(sessions=sessions, concurrency=concurrency, **config_overrides)
    collector = RunCollector(window_ms=10_000)
    counters = SessionCounters()
    wrapped = counting_send(send, counters)
    generator = LoadGenerator(seed=1, input_tokens=64)

    async def run_one(session_index: int) -> object:
        plan = ses.SessionPlan(
            session_index=session_index,
            config=config,
            max_output_tokens=32,
            stream=True,
            reasoning_effort=None,
            context_limit=None,
            uid_prefix="",
        )
        return await ses.run_session(
            plan,
            generator=generator,
            send=wrapped,
            collector=collector,
            now_ms=_clock(),
            sample_factory=lambda: RequestSample(request_uid=""),
        )

    await run_session_pool(sessions=sessions, concurrency=concurrency, run_one=run_one, counters=counters)
    return collector, counters


class TestTotals:
    async def test_ten_sessions_two_at_a_time_make_150_requests(self):
        """默认配置：10 会话、并发 2、每会话 5 轮 × (2 次工具往返 + 1 次最终回答) = 150 次请求。"""
        send = FakeSend(latency=0.005)
        collector, counters = await _pool(10, 2, send)
        assert send.total == 150
        assert counters.requests_finished == 150
        assert counters.sessions_started == 10 and counters.sessions_finished == 10
        assert collector.summary(elapsed_ms=1000, inflight=0).requests == 150

    @pytest.mark.parametrize(("sessions", "concurrency"), [(10, 1), (10, 2), (10, 5), (10, 10), (4, 3)])
    async def test_concurrency_does_not_change_total_requests(self, sessions, concurrency):
        """提高并发会话数不改变计划总量——只改变同时跑几个。"""
        send = FakeSend(latency=0.005)
        _collector, counters = await _pool(sessions, concurrency, send)
        assert counters.requests_finished == sessions * 5 * 3
        assert counters.sessions_finished == sessions

    async def test_tools_disabled_makes_50_requests(self):
        send = FakeSend(latency=0.005)
        _collector, counters = await _pool(10, 2, send, tools={"enabled": False})
        assert counters.requests_finished == 50

    async def test_every_session_runs_exactly_once(self):
        send = FakeSend(latency=0.005)
        await _pool(10, 2, send)
        assert sorted(send.per_session) == list(range(10))
        assert all(n == 15 for n in send.per_session.values())


class TestConcurrency:
    async def test_never_more_sessions_than_the_limit(self):
        """同时活跃的调用数不超过并发上限（一个会话内串行，所以调用并发 = 会话并发）。"""
        send = FakeSend(latency=0.02)
        await _pool(12, 3, send)
        assert send.peak_active <= 3
        assert send.peak_active == 3  # 会话数足够多，应当达到上限

    async def test_concurrency_one_is_strictly_serial(self):
        send = FakeSend(latency=0.01)
        await _pool(5, 1, send)
        assert send.peak_active == 1
        # 严格串行：会话按序号一个接一个跑完
        order = [s for _t, s, _n in send.log]
        assert order == sorted(order)

    async def test_turns_of_different_sessions_interleave(self):
        """各会话的轮次自然交错，不是「全体第 1 轮结束再开第 2 轮」的同步模拟。"""
        send = FakeSend(latency=0.01)
        await _pool(4, 4, send)
        # 4 个会话并发：前 4 次调用应是 4 个不同会话各自的第 1 次
        first_four = [(s, n) for _t, s, n in send.log[:4]]
        assert [s for s, _n in first_four] == [0, 1, 2, 3]
        assert [n for _s, n in first_four] == [0, 0, 0, 0]
        # 第 5 次：某个会话的第 2 次——在其余会话第 1 次都发出之后、但不必等它们跑完
        assert send.log[4][2] == 1

    async def test_more_sessions_than_concurrency_are_queued(self):
        send = FakeSend(latency=0.005)
        await _pool(7, 2, send)
        assert send.total == 7 * 15
        assert send.peak_active == 2


class TestCounters:
    async def test_request_counts_track_calls_not_sessions(self):
        """并发按会话、进度按请求：两个数不相等。"""
        send = FakeSend(latency=0.005)
        _collector, counters = await _pool(10, 2, send)
        assert counters.sessions_finished == 10
        assert counters.requests_finished == 150
        assert counters.requests_inflight == 0

    async def test_failed_requests_are_counted_as_finished(self):
        """失败的调用也是「这次调用结束了」：计入完成数，进度不会卡住。"""

        class FailingAfter(FakeSend):
            async def __call__(self, messages, tool_choice, sample, result):
                await super().__call__(messages, tool_choice, sample, result)
                if self.total == 7:
                    sample.status = "failed"
                    sample.error_kind = "http_status"

        send = FailingAfter(latency=0.005)
        collector, counters = await _pool(3, 2, send)
        # 一个会话在第 7 次全局调用处失败终止，其调用少于 15
        assert counters.requests_finished == send.total
        assert collector.summary(elapsed_ms=1000, inflight=0).failed == 1
        assert counters.requests_inflight == 0


class TestStop:
    async def test_stop_cancels_inflight_sessions_as_cancelled(self):
        """用户停止：在途调用记「已取消」，不是失败。"""
        send = FakeSend(latency=0.01, hang_after=20)
        collector = RunCollector(window_ms=10_000)
        counters = SessionCounters()
        wrapped = counting_send(send, counters)
        generator = LoadGenerator(seed=1, input_tokens=64)
        config = AgentConfig(sessions=10, concurrency=3)

        async def run_one(session_index: int) -> object:
            plan = ses.SessionPlan(
                session_index=session_index,
                config=config,
                max_output_tokens=32,
                stream=True,
                reasoning_effort=None,
                context_limit=None,
                uid_prefix="",
            )
            return await ses.run_session(
                plan,
                generator=generator,
                send=wrapped,
                collector=collector,
                now_ms=_clock(),
                sample_factory=lambda: RequestSample(request_uid=""),
            )

        task = asyncio.ensure_future(run_session_pool(sessions=10, concurrency=3, run_one=run_one, counters=counters))
        await asyncio.sleep(0.3)  # 跑过 20 次调用后，3 个会话都挂在第 21+ 次调用上
        assert counters.requests_inflight == 3
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        summary = collector.summary(elapsed_ms=300, inflight=counters.requests_inflight)
        assert summary.cancelled == 3
        assert summary.failed == 0
        # requests 不含取消：已结束的非取消请求至少 20 个，加上 3 个取消即发出的总数至少 23
        assert summary.requests >= 20
        assert summary.requests + summary.cancelled >= 23
        assert counters.requests_inflight == 0
        assert counters.requests_finished == send.total
        # 会话活跃区间成对结束：在途会话归零
        assert collector._active == 0

    async def test_pool_returns_when_all_sessions_done(self):
        send = FakeSend(latency=0.005)
        task = asyncio.ensure_future(_pool(4, 2, send))
        await asyncio.wait_for(task, timeout=5)  # 不取消也能自己结束


class TestUnexpectedError:
    """一个会话抛出执行器自身的缺陷（不是模型失败）时，会话池怎么收场。"""

    @staticmethod
    def _record_on(loop, records: list[BaseException]) -> None:
        """收起事件循环报告的「任务异常从未被取回」，用来断言没有异常被遗落。"""

        def handler(_loop, context):
            if "never retrieved" in str(context.get("message", "")):
                records.append(context.get("exception"))

        loop.set_exception_handler(handler)

    async def test_one_failing_session_cancels_the_rest_before_raising(self):
        """异常向上传，且其余在途会话先被取消并等完。

        碰到第一个异常就直接抛的话，兄弟会话没人取消——它们会带着一个马上要关闭的
        客户端继续发压，成为没人管的孤儿。
        """
        finished: list[int] = []
        cancelled: list[int] = []

        async def run_one(session_index: int) -> object:
            try:
                if session_index == 0:
                    await asyncio.sleep(0.01)
                    raise RuntimeError("会话执行器的缺陷")
                await asyncio.sleep(5.0)
                finished.append(session_index)
            except asyncio.CancelledError:
                cancelled.append(session_index)
                raise
            return None

        pool = asyncio.ensure_future(run_session_pool(sessions=8, concurrency=4, run_one=run_one))
        with pytest.raises(RuntimeError, match="会话执行器的缺陷"):
            await pool

        # 池协程返回时在途会话已经收完：没有残留任务，也没有会话「自己跑完」
        orphans = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
        assert orphans == []
        assert finished == [], "兄弟会话没被取消，自己跑完了"
        assert sorted(cancelled) == [1, 2, 3], f"在途的三个兄弟会话都应被取消，实际：{cancelled}"

    async def test_errors_from_every_finished_session_are_retrieved(self):
        """同一批结束的会话里不止一个带异常：每个都要被取出来，不能遗落。

        遗落的异常会在任务被回收时由事件循环报「Task exception was never retrieved」。
        """
        loop = asyncio.get_running_loop()
        unretrieved: list[BaseException] = []
        self._record_on(loop, unretrieved)

        async def run_one(session_index: int) -> object:
            await asyncio.sleep(0.01)
            raise ValueError(f"会话 {session_index} 的缺陷")

        try:
            with pytest.raises(ValueError):
                await run_session_pool(sessions=4, concurrency=4, run_one=run_one)
            # 任务销毁时才检查异常有没有被取回：让循环跑几轮并回收
            for _ in range(5):
                await asyncio.sleep(0)
            gc.collect()
            for _ in range(5):
                await asyncio.sleep(0)
        finally:
            loop.set_exception_handler(None)
        assert unretrieved == [], f"有已结束会话的异常没被取回：{unretrieved!r}"


class TestCountingSend:
    async def test_inflight_goes_up_and_down_around_send(self):
        counters = SessionCounters()
        seen: list[int] = []

        async def send(messages, tool_choice, sample, result):
            seen.append(counters.requests_inflight)
            sample.status = "succeeded"

        wrapped = counting_send(send, counters)
        sample = RequestSample(request_uid="x")
        await wrapped([], None, sample, CallResult())
        assert seen == [1]
        assert counters.requests_inflight == 0
        assert counters.requests_finished == 1

    async def test_cancelled_send_still_counts_as_finished(self):
        counters = SessionCounters()

        async def send(messages, tool_choice, sample, result):
            raise asyncio.CancelledError()

        wrapped = counting_send(send, counters)
        with pytest.raises(asyncio.CancelledError):
            await wrapped([], None, RequestSample(request_uid="x"), CallResult())
        assert counters.requests_inflight == 0
        assert counters.requests_finished == 1
