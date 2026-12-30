"""基准测试看门狗：启动扫描 / 心跳超时判定 / 装配（开关、启动失败、注册了哪些任务）。

不连真实数据库。两个判定函数各是一条条件更新，这里验证两件事：
- **语句结构**：WHERE 限定了哪些状态、带不带时间阈值，SET 写了哪些列。做法是让会话
  替身把语句记下来再读出来断言，不替数据库求值——求值语义由真实 PostgreSQL 负责；
- **返回值**：改动行数取自 ``rowcount``，没改到行时返回 0。

装配部分用真实的 ``BackgroundTaskManager``：关闭开关后什么都不注册；启动扫描抛异常
不阻塞控制平面启动；开关打开时注册执行循环与看门狗两个常驻任务。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.sql.dml import Update

from llmpod.apps.manager.benchmark import executor as ex
from llmpod.apps.manager.benchmark import watchdog as wd
from llmpod.utils.taskwatch import BackgroundTaskManager

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
ACTIVE_IN = "benchmark_run.status IN ('running', 'stopping')"


class RecordingSession:
    """记下收到的每条语句，并回报一个固定改动行数的会话替身。"""

    def __init__(self, rowcount: int = 0) -> None:
        self.statements: list = []
        self._rowcount = rowcount

    async def execute(self, stmt):
        self.statements.append(stmt)
        session = self

        class _Result:
            rowcount = session._rowcount

        return _Result()


def _only_update(session: RecordingSession) -> Update:
    assert len(session.statements) == 1, "每个判定函数只应发出一条更新语句"
    stmt = session.statements[0]
    assert isinstance(stmt, Update)
    return stmt


def _where_sql(stmt: Update) -> str:
    return str(stmt.whereclause.compile(compile_kwargs={"literal_binds": True}))


def _set_values(stmt: Update) -> dict:
    values = {}
    for col, val in dict(stmt._values).items():
        values[col.key] = val.value if hasattr(val, "value") else val
    return values


@contextlib.asynccontextmanager
async def _closed_context(error: Exception) -> AsyncIterator[None]:
    """``get_db_context`` 的替身：一进入就抛 ``error``（模拟数据库不可用）。"""
    raise error
    yield None


@contextlib.asynccontextmanager
async def _session_context(session: RecordingSession) -> AsyncIterator[RecordingSession]:
    """``get_db_context`` 的替身：正常进入并交出给定的会话。"""
    yield session


class TestAdoptOrphanRuns:
    """启动扫描：控制平面重启后遗留的 running / stopping 标失败，不重放。"""

    async def test_targets_every_active_run_regardless_of_heartbeat(self):
        session = RecordingSession()
        await wd.adopt_orphan_runs(session)
        stmt = _only_update(session)
        assert stmt.table.name == "benchmark_run"
        # 只看状态、不看时间：重启意味着上一进程的执行协程已经消失，心跳再新也没人推进
        assert _where_sql(stmt) == ACTIVE_IN

    async def test_writes_lost_executor_failure(self):
        session = RecordingSession()
        await wd.adopt_orphan_runs(session)
        values = _set_values(_only_update(session))
        assert sorted(values) == ["error_kind", "error_message", "finished_at", "status"]
        assert values["status"] == "failed"
        assert values["error_kind"] == wd.ERROR_EXECUTOR_LOST
        assert "重启" in values["error_message"]
        assert values["finished_at"] is not None

    async def test_returns_number_of_changed_rows(self):
        assert await wd.adopt_orphan_runs(RecordingSession(rowcount=0)) == 0
        assert await wd.adopt_orphan_runs(RecordingSession(rowcount=3)) == 3

    async def test_result_without_rowcount_counts_as_zero(self):
        """结果对象没带 rowcount 时按 0 处理，不当作改到了行。"""

        class BareResultSession:
            async def execute(self, stmt):
                return object()

        assert await wd.adopt_orphan_runs(BareResultSession()) == 0


class TestMarkStaleRuns:
    """看门狗：最后一次活动早于阈值的 running / stopping 标失败。"""

    async def test_targets_active_runs_whose_last_activity_is_before_threshold(self):
        session = RecordingSession()
        await wd.mark_stale_runs(session, now=NOW, timeout_seconds=60)
        where = _where_sql(_only_update(session))
        # 活动时刻取心跳；心跳为空（刚领取、还没落过库）按领取时刻算
        expected_threshold = (NOW - timedelta(seconds=60)).isoformat(sep=" ")
        assert ACTIVE_IN in where
        assert "coalesce(benchmark_run.heartbeat_at, benchmark_run.started_at) <" in where
        assert expected_threshold in where

    async def test_writes_hung_executor_failure(self):
        session = RecordingSession()
        await wd.mark_stale_runs(session, now=NOW, timeout_seconds=60)
        values = _set_values(_only_update(session))
        assert sorted(values) == ["error_kind", "error_message", "finished_at", "status"]
        assert values["status"] == "failed"
        assert values["error_kind"] == wd.ERROR_EXECUTOR_HUNG
        assert "心跳" in values["error_message"]
        assert values["finished_at"] == NOW

    async def test_returns_number_of_changed_rows(self):
        assert await wd.mark_stale_runs(RecordingSession(rowcount=0), now=NOW) == 0
        assert await wd.mark_stale_runs(RecordingSession(rowcount=2), now=NOW) == 2


class TestWatchdogRound:
    """看门狗单轮：数据库出错只记日志；超时阈值在没传入时取自配置。"""

    async def test_database_error_does_not_escape(self, monkeypatch):
        def broken_context():
            return _closed_context(RuntimeError("数据库瞬时断开"))

        monkeypatch.setattr(wd, "get_db_context", broken_context)
        await wd._stale_once()  # 不抛即通过

    @pytest.mark.parametrize("configured_seconds", [15.0, 90.0])
    async def test_timeout_comes_from_settings_when_not_given(self, monkeypatch, configured_seconds):
        """单轮判定不传超时：阈值相对当前时刻回退的秒数必须等于配置值。"""
        session = RecordingSession()
        monkeypatch.setattr(wd, "get_db_context", lambda: _session_context(session))
        monkeypatch.setattr(wd.settings, "benchmark_heartbeat_timeout_seconds", configured_seconds, raising=False)

        before = datetime.now(timezone.utc)
        await wd._stale_once()
        after = datetime.now(timezone.utc)

        where = _where_sql(_only_update(session))
        threshold_text = where.split("<", 1)[1].strip().strip("'")
        threshold = datetime.fromisoformat(threshold_text)
        # 阈值 = 判定那一刻 − 配置秒数；判定那一刻落在 [before, after] 之间
        assert before - timedelta(seconds=configured_seconds) <= threshold
        assert threshold <= after - timedelta(seconds=configured_seconds)


class TestStartBenchmarkTask:
    """装配：``control_plane_lifespan`` 启动控制平面时调用。"""

    @pytest.fixture
    def installed(self, monkeypatch):
        """记录被装上的执行器。执行循环只是装上、不真跑（用例里不启动它）。"""
        installed: list[ex.BenchmarkExecutor] = []
        monkeypatch.setattr(ex, "_executor", None)

        def fake_install() -> ex.BenchmarkExecutor:
            executor = ex.BenchmarkExecutor()
            monkeypatch.setattr(ex, "_executor", executor)
            installed.append(executor)
            return executor

        monkeypatch.setattr(ex, "install_executor", fake_install)
        return installed

    @pytest.fixture
    def idle_loop(self, monkeypatch):
        """执行循环替身：领到就挂起，直到被取消（不让它去连数据库）。"""
        started = asyncio.Event()

        async def run_forever(self) -> None:
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(ex.BenchmarkExecutor, "run_forever", run_forever)
        return started

    async def test_disabled_switch_registers_nothing(self, monkeypatch, installed):
        monkeypatch.setattr(wd.settings, "benchmark_enabled", False, raising=False)
        manager = BackgroundTaskManager()
        await wd.start_benchmark_task(manager)
        assert manager._tasks == {}
        assert installed == []  # 执行器也没装

    @pytest.mark.parametrize("scan_outcome", ["ok", "raises"])
    async def test_enabled_registers_executor_loop_and_watchdog(self, monkeypatch, installed, idle_loop, scan_outcome):
        """开关打开：先跑启动扫描，再注册执行循环与看门狗。扫描失败也不影响注册。"""
        monkeypatch.setattr(wd.settings, "benchmark_enabled", True, raising=False)
        opened: list[str] = []
        session = RecordingSession()

        @contextlib.asynccontextmanager
        async def db_context():
            opened.append("open")
            if scan_outcome == "raises":
                raise RuntimeError("数据库未就绪")
            yield session

        monkeypatch.setattr(wd, "get_db_context", db_context)
        manager = BackgroundTaskManager()
        try:
            await wd.start_benchmark_task(manager)
            assert sorted(manager._tasks) == ["benchmark-executor", "benchmark-watchdog"]
            assert opened == ["open"]  # 启动扫描开过一次库，且先于任务注册
            # 扫描成功时那条更新语句确实发出去了；扫描失败时没发出
            assert len(session.statements) == (1 if scan_outcome == "ok" else 0)
            await asyncio.wait_for(idle_loop.wait(), timeout=2.0)  # 执行循环确实跑起来了
            for task in manager._tasks.values():
                assert not task.done()
        finally:
            await manager.stop()
