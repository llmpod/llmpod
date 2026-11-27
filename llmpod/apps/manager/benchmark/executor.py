"""基准测试执行循环：领取 queued 的 run、按冻结配置发压、采样聚合、周期落库、定稿。

控制平面进程内的一个受监督长协程（挂在后台任务中心），不新增进程。协调方式是
「进程内事件 + DB 状态兜底」：创建与停止经进程内事件即时唤醒本循环（任务来了才醒，
没任务零开销休眠）；run 的状态只以 DB 的状态列为准——事件丢失时有兜底路径，多实例时
同一 run 也只会被领取一次。

状态机（见 contract.BenchmarkRun 各状态注释）::

    queued ──领取──> running ──计划执行完──> completed
                        │└──停止──> stopping ──取消在途并定稿──> stopped
                        ├──执行器异常──────────────────────> failed(executor_error)
                        └──心跳停止（看门狗）──────────────> failed(executor_hung)

所有状态迁移都是**条件更新**（WHERE 带当前状态、看影响行数）：停止与自然完成几乎
同时发生时先到终态者胜；看门狗标了 failed 之后执行器不会再覆盖它。
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable

from sqlalchemy import select, update

import httpx

import llmpod
from llmpod.apps.manager.benchmark.contract import (
    BenchmarkConfig,
    BenchmarkInterval,
    BenchmarkModelSnapshot,
    BenchmarkSummary,
    ExecutorInfo,
    ExecutorTimeouts,
    LandingSummary,
    RequestSample,
    changed_rows,
    connection_pool_size,
    nearest_rank,
)
from llmpod.apps.manager.benchmark.driver import RequestSpec, execute_request
from llmpod.apps.manager.benchmark.loadgen import LoadGenerator
from llmpod.apps.manager.benchmark.scheduler import (
    ConcurrencySchedule,
    FixedSchedule,
    RampSchedule,
    RunCounters,
    SessionCounters,
    counting_send,
    run_closed_loop,
    run_session_pool,
)
from llmpod.apps.manager.benchmark.session import SessionPlan, run_session, tool_definitions
from llmpod.apps.manager.benchmark.stats import RunCollector, landing_summary
from llmpod.config.settings import settings
from llmpod.db import get_db_context
from llmpod.models import BenchmarkRun, RequestLog
from llmpod.models.benchmark import BenchmarkRun as RunRow
from llmpod.services.api_key_service import ensure_active_platform_key

log = logging.getLogger("llmpod.apps.manager.benchmark.executor")

# 压测用的平台 Key 保留名：固定身份，调用日志里按它就能认出压测流量
BENCHMARK_PLATFORM_KEY_NAME = "benchmark-executor"

# 事件循环延迟告警阈值（秒）：超过它说明发压端自己饱和了，数据可能受客户端限制。
# 启发式常量，不做成配置——没人会调。
LOOP_LAG_ALERT_SECONDS = 0.2

# Coding Agent 的时间窗口长度（毫秒）：会话长短不一、没有阶段边界，按固定 10 秒切
AGENT_WINDOW_MS = 10_000

# 落库时回查调用日志的批大小：IN 列表太长会撑大语句，分批查
LANDING_QUERY_BATCH = 1000

# 执行器内部错误类别
ERROR_EXECUTOR_ERROR = "executor_error"

# 运行中的状态集合：落库与看门狗只认这些
ACTIVE_STATUSES = (RunRow.STATUS_RUNNING, RunRow.STATUS_STOPPING)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# 进度（纯函数）
# ---------------------------------------------------------------------------
def compute_progress(
    *,
    status: str,
    elapsed_ms: float,
    planned_duration_seconds: int | None,
    completed_requests: int,
    planned_requests: int | None,
) -> int:
    """进度 0–100。运行期封顶 99（排空期不顶满，100 只属于完成态）。

    固定并发 / 阶梯按经过时间占计划时长的比例；Coding Agent 按完成请求数占计划请求数
    的比例。已停止的定格在定稿那一刻的值；失败的沿用最后一次落库的值（由调用方保留）。
    """
    if status == RunRow.STATUS_COMPLETED:
        return 100
    if status == RunRow.STATUS_QUEUED:
        return 0
    ratio: float | None = None
    if planned_requests is not None and planned_requests > 0:
        ratio = completed_requests / planned_requests
    elif planned_duration_seconds is not None and planned_duration_seconds > 0:
        ratio = elapsed_ms / (planned_duration_seconds * 1000.0)
    if ratio is None:
        return 0
    return min(int(ratio * 100), 99)


# ---------------------------------------------------------------------------
# 持久化：每个函数一个明确的状态迁移，都是条件更新
# ---------------------------------------------------------------------------
class RunLost(Exception):
    """落库时发现 run 的状态已不归本执行器管（被看门狗标了失败、或被别处改了终态）。"""


@dataclass(frozen=True, slots=True)
class ClaimedRun:
    """领取成功的 run：执行所需的全部输入（配置与快照已按契约解析）。"""

    run_id: int
    config: BenchmarkConfig
    model: BenchmarkModelSnapshot
    executor_info: ExecutorInfo  # 领取时写入库的那份，执行期间在它上面叠加延迟摘要


async def claim_next_run(db) -> ClaimedRun | None:
    """领取最早的一条 queued run：条件更新抢到才算数，抢不到返回 None。

    条件更新是防多实例双执行的唯一屏障——「先查再改」在两个实例同时执行时会都成功。
    """
    row = (
        await db.execute(
            select(BenchmarkRun).where(BenchmarkRun.status == RunRow.STATUS_QUEUED).order_by(BenchmarkRun.id).limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    # 领取发生在契约解析之前，连接池大小只能先从原始配置字典里取
    info = ExecutorInfo(
        hostname=socket.gethostname(),
        pid=os.getpid(),
        version=llmpod.__version__,
        pool_size=connection_pool_size(_target_concurrency_of(row.config)),
    )
    now = _utcnow()
    result = await db.execute(
        update(BenchmarkRun)
        .where(BenchmarkRun.id == row.id, BenchmarkRun.status == RunRow.STATUS_QUEUED)
        .values(status=RunRow.STATUS_RUNNING, started_at=now, heartbeat_at=now, executor_info=info.model_dump())
    )
    claimed = changed_rows(result) == 1
    if not claimed:
        return None
    try:
        config = BenchmarkConfig.model_validate(row.config)
        model = BenchmarkModelSnapshot.model_validate(row.model_snapshot)
    except ValueError as e:
        # 冻结的配置与当前契约对不上（契约演进后旧 run 仍排队）：明确失败，不带着
        # 猜出来的配置去发压
        await _mark_failed(db, row.id, ERROR_EXECUTOR_ERROR, f"冻结的配置无法按当前契约解析：{e}")
        return None
    return ClaimedRun(run_id=row.id, config=config, model=model, executor_info=info)


def _target_concurrency_of(config: dict) -> int:
    """从原始配置字典取目标并发（领取时要先于契约解析算连接池大小）。"""
    mode = config.get("mode")
    if mode == "ramp" and isinstance(config.get("ramp"), dict):
        return int(config["ramp"].get("max") or 1)
    if mode == "fixed" and isinstance(config.get("fixed"), dict):
        return int(config["fixed"].get("concurrency") or 1)
    if mode == "agent" and isinstance(config.get("agent"), dict):
        return int(config["agent"].get("concurrency") or 1)
    return 1


async def _mark_failed(db, run_id: int, error_kind: str, message: str) -> bool:
    """把 run 标为失败。只有它仍在运行态时才改（不覆盖已有的终态）。"""
    result = await db.execute(
        update(BenchmarkRun)
        .where(BenchmarkRun.id == run_id, BenchmarkRun.status.in_(ACTIVE_STATUSES))
        .values(status=RunRow.STATUS_FAILED, error_kind=error_kind, error_message=message, finished_at=_utcnow())
    )
    return changed_rows(result) == 1


async def flush_progress(
    db,
    run_id: int,
    *,
    summary: BenchmarkSummary,
    timeline: list[BenchmarkInterval],
    executor_info: ExecutorInfo,
) -> None:
    """周期落库：汇总、时间窗口、心跳。run 已不归本执行器管时抛 :class:`RunLost`。"""
    result = await db.execute(
        update(BenchmarkRun)
        .where(BenchmarkRun.id == run_id, BenchmarkRun.status.in_(ACTIVE_STATUSES))
        .values(
            summary=summary.model_dump(),
            timeline=[window.model_dump() for window in timeline],
            executor_info=executor_info.model_dump(),
            heartbeat_at=_utcnow(),
        )
    )
    if changed_rows(result) != 1:
        raise RunLost(f"run {run_id} 的状态已不在运行态，停止为它落库")


@dataclass(frozen=True, slots=True)
class FinalOutcome:
    """一次执行的结局：到达的终态，以及定稿的汇总、时间窗口与执行器信息。"""

    status: str  # completed | stopped
    summary: BenchmarkSummary
    timeline: list[BenchmarkInterval]
    executor_info: ExecutorInfo


# 每个终态只允许从哪个状态迁移过来。执行器只写 completed 与 stopped 两个终态
# （failed 由启动扫描与看门狗写）。
_FINALIZE_FROM = {
    RunRow.STATUS_COMPLETED: RunRow.STATUS_RUNNING,
    RunRow.STATUS_STOPPED: RunRow.STATUS_STOPPING,
}


async def finalize_run(db, run_id: int, outcome: FinalOutcome) -> bool:
    """写终态。条件更新：只从该终态的前置状态迁移，已经被别处写定的终态不覆盖。

    返回是否写成功。没写成功说明 run 的状态已不是这个结局的前置状态——例如看门狗
    已标了失败，或停止请求与自然完成撞在一起、另一条路径先写了。
    """
    expected = _FINALIZE_FROM[outcome.status]
    values = {
        "summary": outcome.summary.model_dump(),
        "timeline": [window.model_dump() for window in outcome.timeline],
        "executor_info": outcome.executor_info.model_dump(),
        "finished_at": _utcnow(),
    }
    result = await db.execute(
        update(BenchmarkRun)
        .where(BenchmarkRun.id == run_id, BenchmarkRun.status == expected)
        .values(status=outcome.status, **values)
    )
    return changed_rows(result) == 1


async def landing_rows(db, request_ids: list[str]) -> dict[str, tuple[int, str, int]]:
    """按网关请求号回查调用日志：请求号 → (endpoint_id, 端点展示名, retry_count)。

    只查一次、不重试：网关的计量行是响应发完才在后台落库的，定稿那一刻最后一批可能
    还没写进去。查不到的由调用方计入「未对账」，不当成没有落点。
    """
    rows: dict[str, tuple[int, str, int]] = {}
    for start in range(0, len(request_ids), LANDING_QUERY_BATCH):
        batch = request_ids[start : start + LANDING_QUERY_BATCH]
        result = await db.execute(
            select(
                RequestLog.request_id,
                RequestLog.endpoint_id,
                RequestLog.provider_name,
                RequestLog.retry_count,
            ).where(RequestLog.request_id.in_(batch))
        )
        for request_id, endpoint_id, provider_name, retry_count in result.all():
            if endpoint_id is None:
                continue
            rows[request_id] = (endpoint_id, provider_name or f"端点 {endpoint_id}", int(retry_count or 0))
    return rows


class LoopLagMonitor:
    """事件循环延迟观测：周期性测 ``asyncio.sleep`` 实际多睡了多久。

    发压的流式解析与聚合都在控制平面的事件循环里跑，和它共用循环的管理 API 会受
    影响。延迟大说明发压端自己饱和了——此时的数据可能受客户端限制，不能归因于模型。
    """

    PERIOD_SECONDS = 1.0
    RECENT_SAMPLES = 300

    def __init__(self) -> None:
        self.max_ms = 0.0
        # 最近一段的样本（有界），算 P99 用
        self._recent: deque[float] = deque(maxlen=self.RECENT_SAMPLES)

    def record(self, lag_ms: float) -> None:
        """记入一次延迟测量。样本的唯一入口：最大值与最近样本在这里一起维护。"""
        self.max_ms = max(self.max_ms, lag_ms)
        self._recent.append(lag_ms)

    @property
    def client_limited(self) -> bool:
        """是否出现过超过告警阈值的延迟。"""
        return self.max_ms >= LOOP_LAG_ALERT_SECONDS * 1000.0

    @property
    def p99_ms(self) -> float | None:
        return nearest_rank(sorted(self._recent), 99)

    async def run(self) -> None:
        """常驻：每秒测一次。被取消时结束（取消向上传播）。"""
        while True:
            started = time.monotonic()
            await asyncio.sleep(self.PERIOD_SECONDS)
            self.record((time.monotonic() - started - self.PERIOD_SECONDS) * 1000.0)

    def snapshot(self, base: ExecutorInfo) -> ExecutorInfo:
        """把当前延迟摘要并入执行器信息。"""
        return base.model_copy(update={"loop_lag_max_ms": self.max_ms, "loop_lag_p99_ms": self.p99_ms})


def build_schedule(config: BenchmarkConfig) -> ConcurrencySchedule:
    """由冻结配置得到目标并发的时间表。"""
    if config.mode == "fixed":
        return FixedSchedule(concurrency=config.fixed.concurrency, duration_seconds=config.fixed.duration_seconds)
    if config.mode == "ramp":
        return RampSchedule(
            stage_concurrencies=config.ramp.stage_concurrencies(), stage_seconds=config.ramp.stage_seconds
        )
    raise ValueError(f"暂不支持的基准测试模式: {config.mode}")


def proxy_base_url() -> str:
    """网关内部基址。与在线调试转发同一条规则：优先 ``proxy_internal_url``，未配则回环。"""
    base = settings.proxy_internal_url.strip().rstrip("/")
    return base or f"http://127.0.0.1:{settings.proxy_port}"


@dataclass(slots=True)
class _RunState:
    """一次执行期间在各协程之间共享的量。

    两种计数器对应两类模式：固定并发 / 阶梯用 ``counters``（请求即调度单位），
    Coding Agent 用 ``session_counters``（会话是调度单位，一个会话含多次调用）。
    读进度与在途数一律经 :meth:`completed_requests` / :meth:`inflight_requests`，
    不在外部直接碰哪个计数器。
    """

    claimed: ClaimedRun
    collector: RunCollector
    counters: RunCounters
    session_counters: SessionCounters
    lag: LoopLagMonitor
    base_info: ExecutorInfo
    origin: float  # 单调时钟起点
    planned_duration_seconds: int | None
    planned_requests: int | None

    def now_ms(self) -> float:
        return (time.monotonic() - self.origin) * 1000.0

    @property
    def is_agent(self) -> bool:
        return self.claimed.config.mode == "agent"

    def completed_requests(self) -> int:
        """已结束的模型请求数（进度分子）。"""
        return self.session_counters.requests_finished if self.is_agent else self.counters.finished

    def inflight_requests(self) -> int:
        """在途的模型请求数。"""
        return self.session_counters.requests_inflight if self.is_agent else self.counters.inflight


async def _cancel_and_wait(tasks: list[asyncio.Task]) -> None:
    """取消一组任务并等它们跑完收尾。本协程自己可能正被取消，所以屏蔽。"""
    for task in tasks:
        task.cancel()
    pending = [task for task in tasks if not task.done()]
    if pending:
        await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))


def _build_summary(state: _RunState, *, status: str, landing: LandingSummary | None = None) -> BenchmarkSummary:
    """由采集器算全程汇总，并附上进度与发压端是否饱和的标记。"""
    elapsed_ms = state.now_ms()
    progress = compute_progress(
        status=status,
        elapsed_ms=elapsed_ms,
        planned_duration_seconds=state.planned_duration_seconds,
        completed_requests=state.completed_requests(),
        planned_requests=state.planned_requests,
    )
    return state.collector.summary(
        elapsed_ms=elapsed_ms,
        inflight=state.inflight_requests(),
        landing=landing,
        progress=progress,
        client_limited=state.lag.client_limited,
    )


async def _flush_loop(state: _RunState, run_id: int, flush_seconds: float) -> None:
    """周期落库：每 ``flush_seconds`` 秒写一次汇总、时间窗口与心跳。

    只管落库，不判断停止——停止由执行编排盯着停止事件处理。

    退出只有一种原因：run 已不归本执行器管（:class:`RunLost`，看门狗标了失败等）。
    其它异常（数据库瞬时断开等）只记日志、下一轮再写——一次写失败不该终结整个 run；
    但连续失败会让心跳停掉，届时由看门狗按心跳超时处置，这是有意的兜底关系。
    """
    while True:
        await asyncio.sleep(flush_seconds)
        summary = _build_summary(state, status=RunRow.STATUS_RUNNING)
        timeline = state.collector.timeline(state.now_ms())
        try:
            async with get_db_context() as db:
                await flush_progress(
                    db,
                    run_id,
                    summary=summary,
                    timeline=timeline,
                    executor_info=state.lag.snapshot(state.base_info),
                )
        except RunLost:
            raise
        except Exception:
            log.exception("基准测试 run %s 本轮落库失败，下一轮重试", run_id)


async def read_run_status(db, run_id: int) -> str | None:
    """读 run 当前的状态；行不存在返回 None。"""
    return (await db.execute(select(BenchmarkRun.status).where(BenchmarkRun.id == run_id))).scalar_one_or_none()


async def _finalize(state: _RunState, run_id: int, *, stopped: bool) -> bool:
    """定稿：回查落点、定结局、写终态。返回是否写成功。"""
    async with get_db_context() as db:
        if not stopped:
            # 调度自然结束。停止请求可能恰好在这之后落库：读一次当前状态，
            # 已是 stopping 就按停止出（用户确实点了停止，不该显示成「已完成」）
            current = await read_run_status(db, run_id)
            if current == RunRow.STATUS_STOPPING:
                stopped = True
        final_status = RunRow.STATUS_STOPPED if stopped else RunRow.STATUS_COMPLETED
        rows = await landing_rows(db, state.collector.succeeded_request_ids)
        landing = landing_summary(state.collector.succeeded_request_ids, rows)
        outcome = FinalOutcome(
            status=final_status,
            summary=_build_summary(state, status=final_status, landing=landing),
            timeline=state.collector.timeline(state.now_ms()),
            executor_info=state.lag.snapshot(state.base_info),
        )
        return await finalize_run(db, run_id, outcome)


async def execute_run(claimed: ClaimedRun, *, stop_event: asyncio.Event) -> str | None:
    """执行一个已领取的 run，从发压到定稿。

    返回到达的终态；run 中途易主（看门狗标了失败等）时返回 None。
    执行器自身的任何未预期异常都在这里收口：把 run 标 failed(executor_error)，不让它
    悬在 running。
    """
    config = claimed.config
    is_agent = config.mode == "agent"
    # 固定并发 / 阶梯的窗口粒度与阶段边界来自时间表；Coding Agent 没有时间表，固定 10 秒窗
    if is_agent:
        window_ms, boundaries_ms = AGENT_WINDOW_MS, []
    else:
        schedule = build_schedule(config)
        window_ms, boundaries_ms = schedule.window_ms(), schedule.boundaries_ms()
    state = _RunState(
        claimed=claimed,
        collector=RunCollector(window_ms=window_ms, boundaries_ms=boundaries_ms),
        counters=RunCounters(),
        session_counters=SessionCounters(),
        lag=LoopLagMonitor(),
        # 领取时写进库的那份执行器信息；执行期间只在它上面叠加延迟摘要
        base_info=claimed.executor_info,
        origin=time.monotonic(),
        planned_duration_seconds=config.planned_duration_seconds,
        planned_requests=config.planned_requests,
    )
    try:
        outcome = await _run_phase(
            state, claimed.run_id, stop_event=stop_event, flush_seconds=settings.benchmark_flush_seconds
        )
    except asyncio.CancelledError:
        # 控制平面关闭：不在这里定稿，run 留在 running，由下次启动扫描标 failed(executor_lost)
        raise
    except Exception as e:
        log.exception("基准测试 run %s 执行器内部错误", claimed.run_id)
        async with get_db_context() as db:
            await _mark_failed(
                db, claimed.run_id, ERROR_EXECUTOR_ERROR, f"执行器内部错误：{type(e).__name__}: {e}"[:500]
            )
        return RunRow.STATUS_FAILED
    if outcome.lost:
        log.warning("基准测试 run %s 已不归本执行器管，不写终态", claimed.run_id)
        return None
    return RunRow.STATUS_STOPPED if await _finalize(state, claimed.run_id, stopped=outcome.stopped) else None


# 领取失败后的重试间隔（秒）。领取失败时库里可能已经有排队的 run（比如控制平面刚
# 重启后的首次领取就撞上数据库抖动）：不去重试的话它永远没人领，而「同一时刻只允许
# 一个未结束的测试」又让它挡住所有后续创建，看门狗也不给排队中的 run 设超时。
CLAIM_RETRY_SECONDS = 30.0


class BenchmarkExecutor:
    """基准测试执行器（进程内单例）：领取循环 + 两个进程内事件。

    事件只用来加速，不记录状态：创建与停止经事件即时生效，没任务时零开销休眠；run 的
    状态只以 DB 的状态列为准——事件丢失时有兜底（循环每次启动先领取一次），多实例时
    条件更新保证同一 run 只被领取一次。
    """

    def __init__(self) -> None:
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self.active_run_id: int | None = None

    # -- 路由层调用的两个入口（进程内，同进程直接调用） ---------------------
    def notify_run_created(self) -> None:
        """有新 run 落库：唤醒领取循环。"""
        self._wake.set()

    def notify_stopping(self) -> None:
        """停止请求已落库：让正在执行的 run 取消在途并定稿。没有在跑的 run 时，
        这个信号会在下一次领取前被清空，不会误杀下一个 run。"""
        self._stop.set()

    async def run_forever(self) -> None:
        """长驻主循环：领取 → 执行 → 回来再领；没任务就等唤醒事件。

        循环每次启动（含崩溃后被监督重启）先领取一次再进入等待——覆盖「创建路由已
        置位事件、循环恰好在这一刻重启」的窗口。

        领取抛异常（数据库瞬时不可用等）时等 ``CLAIM_RETRY_SECONDS`` 再试，而不是掉进
        「只有新建才能唤醒」的休眠：否则失败那一刻库里若已有排队的 run，就再也没人来领。
        """
        while True:
            try:
                claimed = await self._claim()
            except Exception:
                log.exception("基准测试领取失败，%s 秒后重试", CLAIM_RETRY_SECONDS)
                await self._sleep_before_retry()
                continue
            if claimed is None:
                await self._wake.wait()
                self._wake.clear()
                continue
            # 旧信号不跨 run：上一个 run 期间的停止事件不能取消这一个
            self._stop.clear()
            self.active_run_id = claimed.run_id
            try:
                final_status = await execute_run(claimed, stop_event=self._stop)
            finally:
                self.active_run_id = None
                # 唤醒事件保留：上一个 run 执行期间可能又有人创建了新 run（事件已置位），
                # 回到循环顶部先领取一次就能接上。这里不清空，清了会丢掉那次唤醒
            if final_status is not None:
                log.info("基准测试 run %s 结束，终态 %s", claimed.run_id, final_status)

    async def _sleep_before_retry(self) -> None:
        """领取失败后等一个重试间隔。期间有人新建 run 则立即被唤醒，不必等满。"""
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=CLAIM_RETRY_SECONDS)
        except TimeoutError:
            return
        self._wake.clear()

    async def _claim(self) -> ClaimedRun | None:
        async with get_db_context() as db:
            return await claim_next_run(db)


# 进程内唯一实例。总开关关闭时不创建（功能整体下线，表与历史记录保留）。
_executor: BenchmarkExecutor | None = None


def install_executor() -> BenchmarkExecutor:
    """创建执行器单例（控制平面启动时调用一次）。重复调用返回已有实例。"""
    global _executor
    if _executor is None:
        _executor = BenchmarkExecutor()
    return _executor


def get_executor() -> BenchmarkExecutor | None:
    """取执行器单例；未安装（总开关关闭）时返回 None，路由层据此拒绝发起测试。"""
    return _executor


@dataclass(slots=True)
class _RunOutcome:
    """运行阶段结束时的产物，供定稿使用。"""

    stopped: bool  # True = 因停止信号而结束（或停止已先落库）
    lost: bool  # True = run 已不归本执行器管，不写终态


async def _run_phase(state: _RunState, run_id: int, *, stop_event: asyncio.Event, flush_seconds: float) -> _RunOutcome:
    """运行阶段：起调度、落库、延迟监控三路并发，直到调度自然结束或收到停止。

    停止先到：取消调度任务——在途请求随之被取消、样本记「已取消」。调度先到：自然
    完成，但若停止已先落库，结局按停止出（见定稿）。落库发现 run 易主：直接返回，不写终态。

    固定并发 / 阶梯与 Coding Agent 的差别只在「调度任务怎么起」（:func:`_start_schedule`）：
    前者是闭环并发循环，后者是会话池。三路等待、取消、易主处理完全一致。
    """
    config = state.claimed.config
    generator = LoadGenerator(seed=config.loadgen.seed, input_tokens=config.input_tokens)
    timeouts = config.timeouts
    limits = httpx.Limits(max_connections=timeouts.pool_size)
    timeout = httpx.Timeout(connect=timeouts.connect_seconds, read=timeouts.read_seconds, write=30.0, pool=10.0)

    async with get_db_context() as db:
        key = await ensure_active_platform_key(db, name=BENCHMARK_PLATFORM_KEY_NAME)
        plaintext = key.plaintext
    if not plaintext:
        # 明文解不出来（密文缺失/损坏）时 plaintext 返回空串而不是抛错。带着空 Key 发压
        # 会让每个请求都 401，整轮跑完才发现——在这里直接判为执行器错误
        raise RuntimeError("压测用的平台 Key 明文无法解密，请到 API 密钥页删除名为 benchmark-executor 的 Key 后重试")
    headers = {"Authorization": f"Bearer {plaintext}"}

    stopped = False
    lost = False
    async with httpx.AsyncClient(base_url=proxy_base_url(), headers=headers, timeout=timeout, limits=limits) as client:
        schedule_task = asyncio.ensure_future(_start_schedule(state, client, generator, config, timeouts))
        lag_task = asyncio.ensure_future(state.lag.run())
        flush_task = asyncio.ensure_future(_flush_loop(state, run_id, flush_seconds))
        stop_waiter = asyncio.ensure_future(stop_event.wait())
        try:
            # 三路谁先到处理谁：调度结束=自然完成；停止事件=叫停；落库循环结束=run 易主
            # （落库循环只在抛 RunLost 时才会结束，必须把它也纳入等待，否则它发现易主后
            # 没人知道，发压会继续、心跳也从此停掉）
            done, _pending = await asyncio.wait(
                {schedule_task, stop_waiter, flush_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if flush_task in done:
                # 落库循环退出的唯一原因是 RunLost。把那个异常接住、转成「run 易主」的
                # 正常返回；别的异常（执行器缺陷）照常向上传
                try:
                    flush_task.result()
                except RunLost:
                    lost = True
                else:
                    raise RuntimeError("落库循环不应正常返回")
                await _cancel_and_wait([schedule_task])
            elif stop_waiter in done:
                stopped = True
                await _cancel_and_wait([schedule_task])
            else:
                # 调度自然结束：若此刻停止已落库，结局也按停止出
                stopped = stop_event.is_set()
                # 只有这里才检查调度任务的结果。上面两条路径是本协程主动取消了它，
                # 对一个被取消的任务调 result() 会重新抛出 CancelledError——在本协程里
                # 接住别人的 CancelledError 会被上层当成「本协程被取消」，停止就永远
                # 定不了稿
                schedule_task.result()
        finally:
            # schedule_task 必须一并取消：外部取消（控制平面关停）落在上面的 wait 上时三个
            # 分支都没跑过，没人取消它；而下面的 async with 随即关闭 httpx 客户端——孤儿
            # 调度任务每次派发都抛「客户端已关闭」，补位循环是同步的，会变成热循环刷日志。
            # 另外两条路径上它已被取消并等完，对一个已结束的任务调 cancel() 不做任何事
            await _cancel_and_wait([schedule_task, flush_task, lag_task, stop_waiter])
        return _RunOutcome(stopped=stopped, lost=lost)


def _start_schedule(
    state: _RunState,
    client: httpx.AsyncClient,
    generator: LoadGenerator,
    config: BenchmarkConfig,
    timeouts: ExecutorTimeouts,
) -> Awaitable[object]:
    """按模式起调度：固定并发 / 阶梯是闭环并发循环，Coding Agent 是会话池。"""
    if config.mode == "agent":
        return _run_agent(state, client, generator, config, timeouts)
    return _run_closed(state, client, generator, config, timeouts)


def _run_closed(
    state: _RunState,
    client: httpx.AsyncClient,
    generator: LoadGenerator,
    config: BenchmarkConfig,
    timeouts: ExecutorTimeouts,
) -> Awaitable[object]:
    """固定并发 / 阶梯：每次请求一条单条 user 消息，内容各请求互不相同。"""

    async def send(index: int, sample: RequestSample) -> None:
        spec = RequestSpec(
            model=state.claimed.model.name,
            messages=generator.messages(index),
            max_tokens=config.max_output_tokens,
            stream=config.stream,
        )
        await execute_request(client, spec, sample, now_ms=state.now_ms, request_seconds=timeouts.request_seconds)

    return run_closed_loop(
        build_schedule(config),
        send=send,
        collector=state.collector,
        now_ms=state.now_ms,
        counters=state.counters,
    )


def _run_agent(
    state: _RunState,
    client: httpx.AsyncClient,
    generator: LoadGenerator,
    config: BenchmarkConfig,
    timeouts: ExecutorTimeouts,
) -> Awaitable[object]:
    """Coding Agent：会话池，每个会话内跑多轮工具往返。

    请求带工具定义；思考开关开启时带 ``reasoning_effort``。模型支不支持由真实响应说话
    （设计上不做能力预检）：不支持时表现为失败样本，或开关被静默忽略——后者由样本上的
    ``saw_reasoning`` 如实反映，报告据此说明。
    """
    agent = config.agent
    tools = tool_definitions()
    effort = agent.thinking.effort if agent.thinking.enabled else None

    async def send(messages: list[dict], tool_choice: dict | str | None, sample: RequestSample, result) -> None:
        spec = RequestSpec(
            model=state.claimed.model.name,
            messages=messages,
            max_tokens=config.max_output_tokens,
            stream=config.stream,
            tools=tools,
            tool_choice=tool_choice,
            reasoning_effort=effort,
        )
        await execute_request(
            client, spec, sample, now_ms=state.now_ms, request_seconds=timeouts.request_seconds, sink=result
        )

    counted = counting_send(send, state.session_counters)

    async def run_one(session_index: int) -> object:
        plan = SessionPlan(
            session_index=session_index,
            config=agent,
            max_output_tokens=config.max_output_tokens,
            stream=config.stream,
            reasoning_effort=effort,
            context_limit=state.claimed.model.executable_context,
            uid_prefix="",
        )
        return await run_session(
            plan,
            generator=generator,
            send=counted,
            collector=state.collector,
            now_ms=state.now_ms,
            sample_factory=lambda: RequestSample(request_uid=""),
        )

    return run_session_pool(
        sessions=agent.sessions, concurrency=agent.concurrency, run_one=run_one, counters=state.session_counters
    )
