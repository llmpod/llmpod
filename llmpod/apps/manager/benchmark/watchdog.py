"""基准测试的后台任务装配：执行循环 + 看门狗，以及启动扫描与心跳超时判定。

``control_plane_lifespan`` 调 :func:`start_benchmark_task` 注册。总开关关闭时整体不注册
（功能下线，表与历史记录保留）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, update

from llmpod.apps.manager.benchmark.executor import install_executor
from llmpod.config.settings import settings
from llmpod.core.taskwatch import BackgroundTaskManager
from llmpod.db import get_db_context
from llmpod.models.benchmark import BenchmarkRun

log = logging.getLogger("llmpod.apps.manager.benchmark.watchdog")

# 执行器失联的两个原因类别（写进 benchmark_run.error_kind）
ERROR_EXECUTOR_LOST = "executor_lost"
ERROR_EXECUTOR_HUNG = "executor_hung"

# 看门狗扫描周期（秒）
WATCHDOG_INTERVAL_SECONDS = 10.0

_LOST_MESSAGE = "控制平面重启，执行中断"
_HUNG_MESSAGE = "执行器心跳停止，执行中断"

# 执行器可能还在推进的两个状态
_ACTIVE = (BenchmarkRun.STATUS_RUNNING, BenchmarkRun.STATUS_STOPPING)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _changed(result) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


async def adopt_orphan_runs(db) -> int:
    """启动扫描：把遗留的 running / stopping 标 failed(executor_lost)。返回改动的行数。

    控制平面重启意味着上一进程的执行协程已经消失，这些 run 不可能再有人推进。
    不重放（不自动继续发压，避免重复负载）；已落库的窗口与汇总保留，未落库的内存
    样本随进程消失。queued 的不动——它们还没起跑，重启后的执行循环会领取。
    """
    result = await db.execute(
        update(BenchmarkRun)
        .where(BenchmarkRun.status.in_(_ACTIVE))
        .values(
            status=BenchmarkRun.STATUS_FAILED,
            error_kind=ERROR_EXECUTOR_LOST,
            error_message=_LOST_MESSAGE,
            finished_at=_utcnow(),
        )
    )
    changed = _changed(result)
    if changed:
        log.warning("启动扫描：%d 个基准测试因控制平面重启而中断，已标为失败", changed)
    return changed


async def mark_stale_runs(db, *, now: datetime | None = None, timeout_seconds: float | None = None) -> int:
    """看门狗：最后一次活动早于阈值的 running / stopping 标 failed(executor_hung)。返回改动的行数。

    活动时刻取心跳；心跳为空（刚领取、还没来得及第一次落库）按领取时刻算。执行器
    随每个落库周期刷新心跳，心跳停了说明执行协程卡死（进程活着但循环挂住）——这是
    进程内执行模型下唯一需要看门狗盯的形态。queued 不设超时：事件驱动下 queued 只
    出现在执行器空闲等待时，不存在「没人领」的情况。

    ``now`` 与 ``timeout_seconds`` 仅供测试注入；运行时取当前时间与配置。
    """
    current = now or _utcnow()
    seconds = timeout_seconds if timeout_seconds is not None else settings.benchmark_heartbeat_timeout_seconds
    stale_before = current - timedelta(seconds=seconds)
    result = await db.execute(
        update(BenchmarkRun)
        .where(
            BenchmarkRun.status.in_(_ACTIVE),
            func.coalesce(BenchmarkRun.heartbeat_at, BenchmarkRun.started_at) < stale_before,
        )
        .values(
            status=BenchmarkRun.STATUS_FAILED,
            error_kind=ERROR_EXECUTOR_HUNG,
            error_message=_HUNG_MESSAGE,
            finished_at=current,
        )
    )
    changed = _changed(result)
    if changed:
        log.warning("看门狗：%d 个基准测试的执行器心跳超时，已标为失败", changed)
    return changed


async def _stale_once() -> None:
    try:
        async with get_db_context() as db:
            await mark_stale_runs(db)
    except Exception:
        log.exception("基准测试看门狗单轮失败")


async def start_benchmark_task(background_tasks: BackgroundTaskManager) -> None:
    """注册执行循环与看门狗（``control_plane_lifespan`` 调）。总开关关闭时不注册。

    启动顺序：先跑启动扫描，再起执行循环——遗留的 running/stopping 先被标失败，
    执行循环随后领取重启前已落库的 queued run。
    """
    if not settings.benchmark_enabled:
        log.info("基准测试总开关关闭，执行循环与看门狗不注册")
        return
    try:
        async with get_db_context() as db:
            await adopt_orphan_runs(db)
    except Exception:
        # 启动扫描失败不阻塞控制平面启动；遗留的 run 由看门狗按心跳超时兜底
        log.exception("基准测试启动扫描失败，遗留的运行中测试将由看门狗按心跳超时处置")
    executor = install_executor()
    background_tasks.start(executor.run_forever, name="benchmark-executor")
    background_tasks.every(_stale_once, name="benchmark-watchdog", interval=WATCHDOG_INTERVAL_SECONDS)
    log.info("基准测试执行循环与看门狗已启动")


__all__ = [
    "ERROR_EXECUTOR_LOST",
    "ERROR_EXECUTOR_HUNG",
    "adopt_orphan_runs",
    "mark_stale_runs",
    "start_benchmark_task",
]
