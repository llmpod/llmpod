"""调度器：决定「什么时候派发多少请求」，三种模式共用一套闭环基座。

固定并发与阶梯压力是同一种东西——**闭环并发**：维持目标数量的在途请求，一个结束
就补一个。不是固定速率的发射器，所以响应变慢时在途数不会无限堆积，恒等于目标并发。
两者的唯一差别是「目标并发随时间怎么变」：固定并发是一张常量表，阶梯是一张分段表。

调度器不碰 HTTP：它拿到的是一个 ``send`` 协程函数（驱动），由它真正发请求并把结果
写进样本。单测换成假驱动即可验证调度语义。

时间用调用方给的时钟 ``now_ms()``（相对 run 起点的毫秒偏移）。

样本由调度器创建、就地交给 ``send`` 填写：``send`` 被取消时不返回值，调度器要在取消
之后仍能把这条样本（状态「已取消」）登记进采集器。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable

from llmpod.apps.manager.benchmark.contract import RequestSample
from llmpod.apps.manager.benchmark.stats import FAILED, RunCollector

log = logging.getLogger("llmpod.apps.manager.benchmark.scheduler")


@dataclass(frozen=True, slots=True)
class Stage:
    """一段时间内的目标并发。``index`` 为 None 表示不分阶段（固定并发）。"""

    concurrency: int
    index: int | None = None


class ConcurrencySchedule:
    """目标并发的时间表：某个时刻该维持多少并发，以及什么时候停止派发。"""

    def stage_at(self, elapsed_ms: float) -> Stage | None:
        """该时刻的目标并发；返回 None 表示计划时间已到、停止派发。"""
        raise NotImplementedError

    def next_boundary_ms(self, elapsed_ms: float) -> float | None:
        """下一个会改变目标并发的时刻（阶段切换或计划结束）；没有则 None。"""
        raise NotImplementedError

    def window_ms(self) -> int:
        """时间窗口的划分粒度（毫秒）。"""
        raise NotImplementedError

    def boundaries_ms(self) -> list[int]:
        """作为窗口边界的时刻（阶梯的阶段切换点）；固定并发没有。"""
        raise NotImplementedError


class FixedSchedule(ConcurrencySchedule):
    """固定并发：全程维持同一目标并发，直到计划时长结束。"""

    def __init__(self, *, concurrency: int, duration_seconds: int, window_ms: int = 10_000) -> None:
        self.concurrency = concurrency
        self.duration_seconds = duration_seconds
        self._window_ms = window_ms

    def stage_at(self, elapsed_ms: float) -> Stage | None:
        if elapsed_ms >= self.duration_seconds * 1000:
            return None
        return Stage(concurrency=self.concurrency)

    def next_boundary_ms(self, elapsed_ms: float) -> float | None:
        return self.duration_seconds * 1000

    def window_ms(self) -> int:
        return self._window_ms

    def boundaries_ms(self) -> list[int]:
        return []


class RampSchedule(ConcurrencySchedule):
    """阶梯压力：并发按阶段逐级抬高，末尾保证包含上限。

    阶段切换只抬高目标、只新增派发，不取消上一阶段在途的请求。最后一个阶段结束即
    停止派发、排空。每个阶段是一个时间窗口；阶段结束后的排空期按 ``drain_window_ms``
    继续切窗。
    """

    def __init__(
        self,
        *,
        stage_concurrencies: list[int],
        stage_seconds: int,
        drain_window_ms: int = 10_000,
    ) -> None:
        if not stage_concurrencies:
            raise ValueError("阶梯至少要有一个阶段")
        self.stage_concurrencies = list(stage_concurrencies)
        self.stage_seconds = stage_seconds
        self._drain_window_ms = drain_window_ms
        self._stage_ms = stage_seconds * 1000

    def stage_at(self, elapsed_ms: float) -> Stage | None:
        index = int(elapsed_ms // self._stage_ms)
        if index >= len(self.stage_concurrencies):
            return None
        return Stage(concurrency=self.stage_concurrencies[index], index=index)

    def next_boundary_ms(self, elapsed_ms: float) -> float | None:
        index = int(elapsed_ms // self._stage_ms)
        return (index + 1) * self._stage_ms

    def window_ms(self) -> int:
        return self._drain_window_ms

    def boundaries_ms(self) -> list[int]:
        return [(index + 1) * self._stage_ms for index in range(len(self.stage_concurrencies))]


# send：派发第 index 个请求，结果就地写进 sample。取消时 sample 记「已取消」后向上传播。
Send = Callable[[int, RequestSample], Awaitable[None]]
NowMs = Callable[[], float]


class RunCounters:
    """调度过程中的即时计数，供执行器算进度与在途数。"""

    __slots__ = ("dispatched", "inflight", "finished")

    def __init__(self) -> None:
        self.dispatched = 0
        self.inflight = 0
        self.finished = 0


async def run_closed_loop(
    schedule: ConcurrencySchedule,
    *,
    send: Send,
    collector: RunCollector,
    now_ms: NowMs,
    counters: RunCounters | None = None,
) -> None:
    """按时间表维持目标并发，直到计划时间到，再等在途请求排空。

    本协程被取消（用户停止）时：先取消全部在途请求、等它们的收尾跑完（样本登记为
    「已取消」），再把取消向上传播。收尾必须跑完，所以等待时屏蔽取消。
    """
    counters = counters if counters is not None else RunCounters()
    inflight: set[asyncio.Task] = set()
    current_window_index: int | None = None

    async def one(index: int, stage: Stage) -> None:
        sample = RequestSample(
            request_uid=f"{index}",
            stage_index=stage.index,
            dispatch_ms=now_ms(),
        )
        collector.session_started(sample.dispatch_ms)
        try:
            await send(index, sample)
        except asyncio.CancelledError:
            # 驱动已把样本记为「已取消」；这里只负责登记，然后把取消传出去让任务结束
            raise
        except Exception:
            # 驱动应当自己接住所有请求级错误；走到这里说明是执行器的缺陷，不是模型的问题
            log.exception("基准测试请求执行出现未预期异常（序号 %s）", index)
            sample.status = FAILED
            sample.error_kind = "executor_error"
            sample.error_detail = "执行器内部错误，详见控制平面日志"
        finally:
            sample.end_ms = now_ms()
            counters.inflight -= 1
            counters.finished += 1
            collector.session_ended(sample.end_ms)
            collector.record(sample)

    try:
        while True:
            elapsed = now_ms()
            stage = schedule.stage_at(elapsed)
            if stage is None:
                break  # 计划时间已到：停止派发，去排空
            # 每进入一个新窗口就标注一次（不是只在阶段变化时）：固定并发全程是同一个
            # 阶段、序号恒为空，若按阶段变化来标注，它的每个窗口都会漏标
            window_index = collector.window_index(elapsed)
            if window_index != current_window_index:
                current_window_index = window_index
                collector.set_stage(window_index, stage_index=stage.index, target_concurrency=stage.concurrency)
            # 补位：ensure_future 只创建任务、不运行它，所以这个循环是同步的，填到目标
            # 并发就退出，不会独占事件循环；真正的让出发生在下面的 wait
            while counters.inflight < stage.concurrency:
                index = counters.dispatched
                counters.dispatched += 1
                counters.inflight += 1
                task = asyncio.ensure_future(one(index, stage))
                inflight.add(task)
            # 等到有请求结束、或到了下一个会改变目标并发的时刻。timeout 为 0 表示该
            # 时刻已到：不等待，立刻回到顶部按新的时刻重新判定阶段
            boundary = schedule.next_boundary_ms(elapsed)
            timeout = None if boundary is None else max((boundary - now_ms()) / 1000.0, 0.0)
            if inflight:
                done, _pending = await asyncio.wait(inflight, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    inflight.discard(task)
            elif timeout:
                await asyncio.sleep(timeout)
        # 排空：在途请求各自结束（受单请求墙钟约束，不会无限等）
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
    except asyncio.CancelledError:
        await cancel_and_wait(inflight)
        raise


async def cancel_and_wait(tasks: Iterable[asyncio.Task]) -> None:
    """取消一组任务并等它们跑完收尾；本协程自己可能正被取消，所以用 shield 屏蔽。

    已完成的任务直接跳过（gather 对它们本就会立刻返回），只为仍在收尾的任务等待。
    """
    tasks = list(tasks)
    for task in tasks:
        task.cancel()
    pending = [task for task in tasks if not task.done()]
    if pending:
        await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))


# ---------------------------------------------------------------------------
# Coding Agent：会话池
# ---------------------------------------------------------------------------
class SessionCounters:
    """会话池的即时计数。

    两个维度分开记：并发上限按**会话**算（同时活跃的会话数），进度按**请求**算
    （完成的模型调用数 / 计划请求数）。一个会话里有十几次调用陆续完成，两个数不相等。
    """

    __slots__ = ("sessions_started", "sessions_finished", "requests_finished", "requests_inflight")

    def __init__(self) -> None:
        self.sessions_started = 0
        self.sessions_finished = 0
        self.requests_finished = 0
        self.requests_inflight = 0


# 会话执行函数：跑完第 session_index 个会话。取消时在途样本记「已取消」后向上传播。
RunOneSession = Callable[[int], Awaitable[object]]


async def run_session_pool(
    *,
    sessions: int,
    concurrency: int,
    run_one: RunOneSession,
    counters: SessionCounters | None = None,
) -> None:
    """同时最多跑 ``concurrency`` 个会话，一个结束就补下一个，总共跑 ``sessions`` 个。

    各会话的轮次自然交错（谁先跑完谁先补位），不做「全体第 1 轮结束再开第 2 轮」的
    同步模拟。没有「计划时间到」的概念——总量由会话数决定。

    本协程被取消（用户停止）时：先取消全部在途会话、等它们的收尾跑完，再把取消向上
    传播。收尾必须跑完，所以等待时屏蔽取消。
    """
    counters = counters if counters is not None else SessionCounters()
    inflight: set[asyncio.Task] = set()
    next_session = 0

    try:
        while True:
            # 补位：ensure_future 只创建任务、不运行它，填到目标并发就退出，不会独占事件循环
            while next_session < sessions and len(inflight) < concurrency:
                task = asyncio.ensure_future(_run_one_tracked(run_one, next_session, counters))
                next_session += 1
                counters.sessions_started += 1
                inflight.add(task)
            if not inflight:
                break  # 全部会话都跑完了
            done, _pending = await asyncio.wait(inflight, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                inflight.discard(task)
            # 会话执行器自身的未预期异常不该被吞——它说明执行器有缺陷，向上传。但先把
            # 这一批的结果都取出来、把其余在途会话收掉：碰到第一个异常就直接抛的话，
            # 兄弟会话没人取消，会带着一个马上要关闭的客户端继续发压
            first_error: BaseException | None = None
            for task in done:
                if task.cancelled():
                    continue
                error = task.exception()
                if error is not None and first_error is None:
                    first_error = error
            if first_error is not None:
                await cancel_and_wait(inflight)
                raise first_error
    except asyncio.CancelledError:
        await cancel_and_wait(inflight)
        raise


async def _run_one_tracked(run_one: RunOneSession, session_index: int, counters: SessionCounters) -> None:
    try:
        await run_one(session_index)
    finally:
        counters.sessions_finished += 1


def counting_send(
    send: Callable[[list[dict], dict | str | None, "RequestSample", object], Awaitable[None]],
    counters: SessionCounters,
) -> Callable[[list[dict], dict | str | None, "RequestSample", object], Awaitable[None]]:
    """给会话执行器的发送函数套上请求计数。

    请求维度在这里数最准：每次模型调用进出 ``send`` 各一次。进入时在途 +1、结束时
    在途 −1 且完成数 +1（无论成功、失败还是取消——取消也是「这次调用结束了」）。
    不去包装采集器：采集器的方法多，手写转发容易漏，而定稿时要用到它的全部读出方法。
    """

    async def wrapped(messages, tool_choice, sample, result) -> None:
        counters.requests_inflight += 1
        try:
            await send(messages, tool_choice, sample, result)
        finally:
            counters.requests_inflight -= 1
            counters.requests_finished += 1

    return wrapped


__all__ = [
    "Stage",
    "ConcurrencySchedule",
    "FixedSchedule",
    "RampSchedule",
    "RunCounters",
    "run_closed_loop",
    "SessionCounters",
    "run_session_pool",
    "counting_send",
]
