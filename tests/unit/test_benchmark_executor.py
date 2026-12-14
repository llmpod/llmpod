"""执行器编排：领取循环 / 三路并发 / 停止 / 定稿 / run 易主 / 看门狗。

不连真实数据库：持久化函数（领取、落库、定稿）换成内存版，专注验证编排——
三路并发谁先到处理谁、停止时在途被取消、定稿按「先到终态者胜」。
持久化函数本身的 SQL 语义由真实 PostgreSQL 上的测试覆盖（见集成测试）。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest

from llmpod.apps.manager.benchmark import executor as ex
from llmpod.apps.manager.benchmark.contract import (
    BenchmarkConfig,
    BenchmarkModelSnapshot,
    CreateBenchmarkRunRequest,
    ExecutorTimeouts,
    GatewayPolicySnapshot,
    LoadgenSpec,
    connection_pool_size,
)
from llmpod.apps.manager.benchmark.loadgen import LOADGEN_VERSION
from tests.unit import _bench_server as srv

PATH = "/v1/chat/completions"


class Key:
    """ensure_active_platform_key 的替身：只用到 plaintext。"""

    def __init__(self, plaintext: str = "sk-test") -> None:
        self.plaintext = plaintext


class MemoryStore:
    """run 行的内存版：按「条件更新」的语义实现领取 / 落库 / 定稿 / 标失败。

    每个方法都遵守与真实 SQL 相同的前置状态条件，返回是否更新到——这样编排层的
    分支（RunLost、定稿失败等）能在没有数据库的情况下被真实触发。
    """

    def __init__(self) -> None:
        self.rows: dict[int, dict] = {}
        self._next_id = 1
        self.flush_count = 0
        self.fail_flushes = 0  # 让接下来 N 次落库抛非 RunLost 的异常

    def add(self, **fields) -> int:
        run_id = self._next_id
        self._next_id += 1
        self.rows[run_id] = {
            "status": "queued",
            "summary": None,
            "timeline": [],
            "heartbeat_at": None,
            "started_at": None,
            "finished_at": None,
            "error_kind": None,
            "error_message": None,
            "executor_info": None,
            **fields,
        }
        return run_id

    async def claim_next_run(self, db):
        for run_id, row in sorted(self.rows.items()):
            if row["status"] != "queued":
                continue
            row["status"] = "running"
            row["started_at"] = datetime.now(timezone.utc)
            row["heartbeat_at"] = datetime.now(timezone.utc)
            info = ex.ExecutorInfo(
                hostname="h",
                pid=1,
                version="t",
                pool_size=ex.connection_pool_size(ex._target_concurrency_of(row["config"])),
            )
            row["executor_info"] = info.model_dump()
            config = BenchmarkConfig.model_validate(row["config"])
            model = BenchmarkModelSnapshot.model_validate(row["model_snapshot"])
            return ex.ClaimedRun(run_id=run_id, config=config, model=model, executor_info=info)
        return None

    async def flush_progress(self, db, run_id, *, summary, timeline, executor_info):
        row = self.rows[run_id]
        if row["status"] not in ("running", "stopping"):
            raise ex.RunLost(f"run {run_id} 不在运行态")
        if self.fail_flushes > 0:
            self.fail_flushes -= 1
            raise RuntimeError("数据库瞬时断开")
        row["summary"] = summary.model_dump()
        row["timeline"] = [w.model_dump() for w in timeline]
        row["executor_info"] = executor_info.model_dump()
        row["heartbeat_at"] = datetime.now(timezone.utc)
        self.flush_count += 1

    async def finalize_run(self, db, run_id, outcome):
        expected = {"completed": "running", "stopped": "stopping"}[outcome.status]
        row = self.rows[run_id]
        if row["status"] != expected:
            return False
        row["status"] = outcome.status
        row["summary"] = outcome.summary.model_dump()
        row["timeline"] = [w.model_dump() for w in outcome.timeline]
        row["executor_info"] = outcome.executor_info.model_dump()
        row["finished_at"] = datetime.now(timezone.utc)
        return True

    async def _mark_failed(self, db, run_id, error_kind, message):
        row = self.rows[run_id]
        if row["status"] not in ("running", "stopping"):
            return False
        row["status"] = "failed"
        row["error_kind"] = error_kind
        row["error_message"] = message
        row["finished_at"] = datetime.now(timezone.utc)
        return True

    async def landing_rows(self, db, request_ids):
        return {}

    async def read_status(self, db, run_id):
        return self.rows[run_id]["status"]


def _config(**overrides) -> dict:
    """一份冻结配置（fixed 模式）。默认短时长——契约默认是 120 秒，测试等不到。

    要改固定并发参数就传 ``fixed={...}``，它替换整个分支。
    """
    fixed = overrides.pop("fixed", {"concurrency": 1, "duration_seconds": 1})
    request = CreateBenchmarkRunRequest(
        model_id=1, mode="fixed", input_tokens=64, max_output_tokens=8, fixed=fixed, **overrides
    )
    config = BenchmarkConfig.from_request(
        request,
        timeouts=ExecutorTimeouts(
            connect_seconds=2, read_seconds=5, request_seconds=8, pool_size=connection_pool_size(4)
        ),
        # 造测试数据，版本号取当前值即可
        loadgen=LoadgenSpec(generator_version=LOADGEN_VERSION, seed=1, token_estimate="估算"),
    )
    return config.model_dump()


def _model_snapshot() -> dict:
    return BenchmarkModelSnapshot(
        route_id=1,
        name="bench-model",
        model_type="llm",
        source="external",
        failover_enabled=True,
        failover_max_retries=2,
        context_source="未登记",
        gateway=GatewayPolicySnapshot(
            upstream_ttfb_timeout_seconds=300,
            upstream_nonstream_timeout_seconds=300,
            upstream_failure_threshold=2,
            upstream_cooldown_seconds=60,
            affinity_enabled=True,
        ),
    ).model_dump()


@pytest.fixture
async def wired(monkeypatch):
    """把执行器的持久化与外部依赖接到内存版 + 受控上游上。

    ``get_db_context`` 的替身与真实实现同形（``@asynccontextmanager``）：真实的那份返回
    的是上下文管理器而不是协程，替身若写成 ``async def`` 会在 ``async with`` 处报错。
    """
    store = MemoryStore()
    server = await srv.ScriptedServer.start()

    @asynccontextmanager
    async def fake_get_db_context():
        yield object()  # 各持久化函数都已被替换，不会真的用这个会话

    async def fake_ensure_key(db, *, name):
        return Key()

    async def fake_read_status(db, run_id):
        return await store.read_status(db, run_id)

    monkeypatch.setattr(ex, "get_db_context", fake_get_db_context)
    monkeypatch.setattr(ex, "ensure_active_platform_key", fake_ensure_key)
    monkeypatch.setattr(ex, "read_run_status", fake_read_status)
    monkeypatch.setattr(ex, "claim_next_run", store.claim_next_run)
    monkeypatch.setattr(ex, "flush_progress", store.flush_progress)
    monkeypatch.setattr(ex, "finalize_run", store.finalize_run)
    monkeypatch.setattr(ex, "_mark_failed", store._mark_failed)
    monkeypatch.setattr(ex, "landing_rows", store.landing_rows)
    monkeypatch.setattr(ex.settings, "benchmark_flush_seconds", 0.05)
    monkeypatch.setattr(ex, "proxy_base_url", lambda: server.base_url)
    wired.store = store
    wired.server = server
    yield wired
    await server.stop()


TERMINAL = ("completed", "stopped", "failed")


async def drive(wired, run_id: int, *, executor: ex.BenchmarkExecutor | None = None) -> ex.BenchmarkExecutor:
    """启动执行器循环、唤醒它，轮询到 run 到终态后停掉循环。返回用过的执行器。

    需要在运行途中发停止信号的用例自己传入执行器实例。
    """
    executor = executor or ex.BenchmarkExecutor()
    task = asyncio.ensure_future(executor.run_forever())
    executor.notify_run_created()
    try:
        for _ in range(400):
            await asyncio.sleep(0.02)
            if wired.store.rows[run_id]["status"] in TERMINAL:
                break
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    return executor


async def _run_one(wired, config: dict | None = None) -> int:
    run_id = wired.store.add(config=config or _config(), model_snapshot=_model_snapshot())
    await drive(wired, run_id)
    return run_id


async def _run_until_terminal(wired, run_id: int) -> None:
    await drive(wired, run_id)


class TestNaturalCompletion:
    @pytest.mark.parametrize("stream", [True, False])
    async def test_arrival_metrics_before_completion_only_for_stream(self, wired, monkeypatch, stream):
        async def handler(_payload, _headers):
            if stream:
                return srv.sse(ttfb=0.01, texts=["a", "中文", "回答"], interval=0.15)
            return srv.json_completion(ttfb=0.45)

        snapshots = []

        async def capture(db, run_id, *, summary, timeline, executor_info):
            if summary.inflight and not summary.requests:
                snapshots.append((summary, timeline[0].stats))
            await wired.store.flush_progress(
                db, run_id, summary=summary, timeline=timeline, executor_info=executor_info
            )

        wired.server.on(PATH, handler)
        monkeypatch.setattr(ex, "flush_progress", capture)
        run_id = await _run_one(wired, _config(stream=stream))
        assert snapshots
        for summary, stats in snapshots:
            assert stats.requests == 0 and stats.success_rate is None
            assert stats.ttft_ms.p95 is None and stats.avg_generation_speed is None
            assert summary.live_output_tokens == stats.live_output_tokens
            assert summary.live_ttft_ms.p95 == stats.live_ttft_ms.p95
        if stream:
            assert any(
                stats.live_output_tokens >= 2
                and stats.live_ttft_ms.p95 is not None
                and stats.live_avg_generation_speed is not None
                for _, stats in snapshots
            )
        else:
            assert all(
                stats.live_output_tokens == 0
                and stats.live_ttft_ms.p95 is None
                and stats.live_avg_generation_speed is None
                for _, stats in snapshots
            )
            final = wired.store.rows[run_id]["summary"]
            assert final["output_throughput"] > 0 and final["mean_total_ms"] > 0
            assert final["ttft_ms"]["p95"] is None and final["avg_generation_speed"] is None

    async def test_run_completes_and_flushes(self, wired):
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["a", "b"]))
        run_id = await _run_one(wired)
        row = wired.store.rows[run_id]
        assert row["status"] == "completed"
        assert row["finished_at"] is not None
        assert row["summary"]["succeeded"] >= 1
        assert row["summary"]["progress"] == 100
        assert row["summary"]["inflight"] == 0
        assert row["summary"]["ttft_ms"]["p50"] is not None
        assert len(row["timeline"]) >= 1
        assert wired.store.flush_count >= 1, "运行期间应有周期落库"
        assert row["executor_info"]["loop_lag_max_ms"] >= 0

    async def test_requests_really_hit_the_upstream(self, wired):
        """发压确实到了上游，带上了平台 Key 与模型名。"""
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        await _run_one(wired)
        assert len(wired.server.requests) >= 1
        first = wired.server.requests[0]
        assert first["headers"]["authorization"] == "Bearer sk-test"
        assert b'"model": "bench-model"' in first["body"] or b'"model":"bench-model"' in first["body"]

    async def test_progress_capped_at_99_while_running(self, wired, monkeypatch):
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        seen = []
        original = wired.store.flush_progress

        async def spy(db, run_id, *, summary, timeline, executor_info):
            seen.append(summary.progress)
            return await original(db, run_id, summary=summary, timeline=timeline, executor_info=executor_info)

        # 必须替换执行器模块里的名字：fixture 已经把原方法的引用绑进了模块属性，
        # 之后再改 store 上的同名属性不会影响执行器实际调用的那个
        monkeypatch.setattr(ex, "flush_progress", spy)
        run_id = await _run_one(wired)
        assert seen, "应有落库"
        assert all(p <= 99 for p in seen)
        assert wired.store.rows[run_id]["summary"]["progress"] == 100


class TestStop:
    async def test_stop_cancels_inflight_and_finalizes_stopped(self, wired):
        """停止：在途取消记已取消，终态 stopped，进度定格不到 100。"""
        wired.server.on(PATH, _slow(interval=0.3))
        run_id = wired.store.add(
            config=_config(fixed={"concurrency": 3, "duration_seconds": 5}), model_snapshot=_model_snapshot()
        )
        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        executor.notify_run_created()
        await asyncio.sleep(0.4)
        assert wired.store.rows[run_id]["status"] == "running"
        # 模拟停止请求落库 + 进程内通知
        wired.store.rows[run_id]["status"] = "stopping"
        executor.notify_stopping()
        for _ in range(200):
            await asyncio.sleep(0.02)
            if wired.store.rows[run_id]["status"] == "stopped":
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        row = wired.store.rows[run_id]
        assert row["status"] == "stopped"
        summary = row["summary"]
        assert summary["cancelled"] >= 1
        assert summary["failed"] == 0
        assert summary["inflight"] == 0
        assert summary["progress"] < 100

    async def test_stop_signal_does_not_leak_into_next_run(self, wired):
        """上一个 run 期间的停止信号不会取消下一个 run。"""
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        first = wired.store.add(config=_config(), model_snapshot=_model_snapshot())
        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        executor.notify_run_created()
        for _ in range(200):
            await asyncio.sleep(0.02)
            if wired.store.rows[first]["status"] == "completed":
                break
        # 空闲期间来一个停止信号（没有在跑的 run）
        executor.notify_stopping()
        second = wired.store.add(config=_config(), model_snapshot=_model_snapshot())
        executor.notify_run_created()
        for _ in range(200):
            await asyncio.sleep(0.02)
            if wired.store.rows[second]["status"] in ("completed", "stopped"):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert wired.store.rows[second]["status"] == "completed"

    async def test_stopping_landed_before_natural_end_gives_stopped(self, wired, monkeypatch):
        """停止已落库但进程内事件没送达，调度自然跑完：终态是 stopped，不显示成已完成。

        只在「定稿前读状态」那一刻把 store 里的状态改成 stopping，其余照常——终态由内存版
        finalize_run 从 stopping 真正迁移到 stopped（不绕过条件更新）。
        """
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        run_id = wired.store.add(
            config=_config(fixed={"concurrency": 1, "duration_seconds": 1}), model_snapshot=_model_snapshot()
        )

        async def stop_lands_at_finalize(db, rid):
            wired.store.rows[rid]["status"] = "stopping"
            return "stopping"

        monkeypatch.setattr(ex, "read_run_status", stop_lands_at_finalize)
        await _run_until_terminal(wired, run_id)
        row = wired.store.rows[run_id]
        assert row["status"] == "stopped"
        assert row["summary"]["progress"] < 100  # 停止定格，不到 100


class TestResilience:
    async def test_flush_failure_does_not_end_the_run(self, wired):
        """一次落库失败只记日志，run 继续，后续落库恢复。"""
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        wired.store.fail_flushes = 1
        run_id = await _run_one(wired)
        assert wired.store.rows[run_id]["status"] == "completed"
        assert wired.store.flush_count >= 1

    async def test_run_lost_stops_dispatch_without_writing_terminal_state(self, wired):
        """看门狗把 run 标了失败：落库发现易主，发压停止，执行器不覆盖终态。"""
        wired.server.on(PATH, _slow(interval=0.2))
        run_id = wired.store.add(
            config=_config(fixed={"concurrency": 2, "duration_seconds": 5}), model_snapshot=_model_snapshot()
        )
        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        executor.notify_run_created()
        await asyncio.sleep(0.2)
        # 模拟看门狗：状态被别处改成 failed
        wired.store.rows[run_id]["status"] = "failed"
        wired.store.rows[run_id]["error_kind"] = "executor_hung"
        watchdog_row = dict(wired.store.rows[run_id])
        flushes_before_watchdog = wired.store.flush_count
        await asyncio.sleep(0.4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        row = wired.store.rows[run_id]
        assert row["status"] == "failed"
        assert row["error_kind"] == "executor_hung"
        # 执行器没有用自己的定稿内容覆盖看门狗留下的行：整行与看门狗写完那一刻相同，
        # 且易主之后再没有一次落库成功过
        assert row == watchdog_row
        assert wired.store.flush_count == flushes_before_watchdog

    async def test_unexpected_error_marks_failed_executor_error(self, wired, monkeypatch):
        """执行器自身异常：run 标 failed(executor_error)，不悬在 running。"""

        async def broken_ensure_key(db, *, name):
            raise RuntimeError("数据库炸了")

        monkeypatch.setattr(ex, "ensure_active_platform_key", broken_ensure_key)
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        run_id = await _run_one(wired)
        row = wired.store.rows[run_id]
        assert row["status"] == "failed"
        assert row["error_kind"] == "executor_error"
        assert "数据库炸了" in row["error_message"]

    async def test_empty_platform_key_is_executor_error(self, wired, monkeypatch):
        """平台 Key 明文解不出来：不带空 Key 去发压。"""

        async def empty_key(db, *, name):
            return Key(plaintext="")

        monkeypatch.setattr(ex, "ensure_active_platform_key", empty_key)
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        run_id = await _run_one(wired)
        assert wired.store.rows[run_id]["status"] == "failed"
        assert len(wired.server.requests) == 0

    async def test_executor_is_idle_without_runs(self, wired):
        """没有任务时不访问任何东西，等唤醒事件。"""
        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        await asyncio.sleep(0.2)
        assert not task.done()
        assert executor.active_run_id is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def test_wake_event_during_run_is_not_lost(self, wired):
        """上一个 run 执行期间创建的新 run，执行完会被领取，不丢事件。"""
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        first = wired.store.add(config=_config(), model_snapshot=_model_snapshot())
        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        executor.notify_run_created()
        await asyncio.sleep(0.05)
        second = wired.store.add(config=_config(), model_snapshot=_model_snapshot())
        executor.notify_run_created()  # 第一个还在跑
        for _ in range(400):
            await asyncio.sleep(0.02)
            if wired.store.rows[second]["status"] in ("completed", "stopped", "failed"):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert wired.store.rows[first]["status"] == "completed"
        assert wired.store.rows[second]["status"] == "completed"

    async def test_claim_failure_is_retried_without_a_new_run(self, wired, monkeypatch):
        """领取抛异常后必须自己重试，不能掉进「只有新建才能唤醒」的休眠。

        失败那一刻库里若已有排队的 run（控制平面重启后的首次领取撞上数据库抖动），不
        重试它就永远没人领；而「同一时刻只允许一个未结束的测试」又让它挡住所有后续创建，
        看门狗也不给排队中的 run 设超时——整个功能就此不可用。
        """
        wired.server.on(PATH, _ok(ttfb=0.0, texts=["x"]))
        run_id = wired.store.add(config=_config(), model_snapshot=_model_snapshot())
        monkeypatch.setattr(ex, "CLAIM_RETRY_SECONDS", 0.05)

        attempts = {"n": 0}
        real_claim = ex.BenchmarkExecutor._claim

        async def claim_fails_twice(self):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise RuntimeError("数据库瞬时断开")
            return await real_claim(self)

        monkeypatch.setattr(ex.BenchmarkExecutor, "_claim", claim_fails_twice)

        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        try:
            # 不通知任何新建事件：全靠失败后的自动重试
            for _ in range(400):
                await asyncio.sleep(0.02)
                if wired.store.rows[run_id]["status"] in ("completed", "stopped", "failed"):
                    break
            assert attempts["n"] >= 3, f"领取只尝试了 {attempts['n']} 次，失败后没有重试"
            assert wired.store.rows[run_id]["status"] == "completed"
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    async def test_new_run_wakes_the_claim_retry_wait_early(self, wired, monkeypatch):
        """重试等待期间有人新建 run：立即被唤醒，不必等满重试间隔。"""
        monkeypatch.setattr(ex, "CLAIM_RETRY_SECONDS", 30.0)
        calls = {"n": 0}

        async def claim_always_fails(self):
            calls["n"] += 1
            raise RuntimeError("数据库瞬时断开")

        monkeypatch.setattr(ex.BenchmarkExecutor, "_claim", claim_always_fails)
        executor = ex.BenchmarkExecutor()
        task = asyncio.ensure_future(executor.run_forever())
        try:
            await asyncio.sleep(0.05)
            first = calls["n"]
            executor.notify_run_created()  # 重试等待中来了新建
            await asyncio.sleep(0.05)
            assert calls["n"] > first, "新建事件没有打断重试等待"
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    async def test_shutdown_cancels_the_scheduler_instead_of_orphaning_it(self, wired):
        """控制平面关停（外部取消 run 协程）：调度任务必须一并取消。

        关停落在三路等待上时，正常结束 / 停止 / 易主三个分支都没跑过。清理清单里漏掉
        调度任务的话，它会带着一个已经关闭的 httpx 客户端继续派发——每次派发都抛异常，
        补位循环又是同步的，变成热循环刷日志，直到进程退出。
        """
        wired.server.on(PATH, _slow(interval=0.2))
        run_id = wired.store.add(
            config=_config(fixed={"concurrency": 4, "duration_seconds": 60}), model_snapshot=_model_snapshot()
        )
        executor = ex.BenchmarkExecutor()
        loop_task = asyncio.ensure_future(executor.run_forever())
        executor.notify_run_created()
        await asyncio.sleep(0.15)
        assert executor.active_run_id == run_id
        dispatched_before = len(wired.server.requests)

        loop_task.cancel()  # 模拟 background_tasks.stop()
        with pytest.raises(asyncio.CancelledError):
            await loop_task

        await asyncio.sleep(0.4)
        orphans = [
            t
            for t in asyncio.all_tasks()
            if t is not asyncio.current_task() and not t.done() and "run_closed_loop" in repr(t.get_coro())
        ]
        assert orphans == [], f"关停后调度任务成了孤儿：{orphans}"
        assert len(wired.server.requests) == dispatched_before, "关停之后孤儿调度任务仍在派发请求"


def _ok(ttfb: float, texts: list[str]) -> object:
    reply = srv.sse(ttfb=ttfb, texts=texts, interval=0.0)

    async def handler(_payload, _headers):
        return reply

    return handler


def _slow(interval: float) -> object:
    reply = srv.sse(ttfb=0.02, texts=["a", "b", "c", "d"], interval=interval)

    async def handler(_payload, _headers):
        return reply

    return handler


class TestProgressFunction:
    """进度的纯函数口径。"""

    def test_completed_is_100_and_queued_is_0(self):
        assert (
            ex.compute_progress(
                status="completed",
                elapsed_ms=0,
                planned_duration_seconds=10,
                completed_requests=0,
                planned_requests=None,
            )
            == 100
        )
        assert (
            ex.compute_progress(
                status="queued", elapsed_ms=0, planned_duration_seconds=10, completed_requests=0, planned_requests=None
            )
            == 0
        )

    def test_running_caps_at_99(self):
        progress = ex.compute_progress(
            status="running",
            elapsed_ms=999_999,
            planned_duration_seconds=10,
            completed_requests=0,
            planned_requests=None,
        )
        assert progress == 99

    def test_time_based_ratio(self):
        progress = ex.compute_progress(
            status="running",
            elapsed_ms=25_000,
            planned_duration_seconds=100,
            completed_requests=0,
            planned_requests=None,
        )
        assert progress == 25

    def test_request_based_ratio_takes_precedence(self):
        """Coding Agent 有计划请求数时按请求数算。"""
        progress = ex.compute_progress(
            status="running", elapsed_ms=0, planned_duration_seconds=None, completed_requests=75, planned_requests=150
        )
        assert progress == 50

    def test_stopped_freezes_at_current_value(self):
        progress = ex.compute_progress(
            status="stopped",
            elapsed_ms=30_000,
            planned_duration_seconds=100,
            completed_requests=0,
            planned_requests=None,
        )
        assert progress == 30


class TestLagMonitor:
    async def test_healthy_loop_is_not_flagged(self):
        """空转的事件循环延迟远低于阈值：不标记。"""
        monitor = ex.LoopLagMonitor()
        task = asyncio.ensure_future(monitor.run())
        await asyncio.sleep(1.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert monitor.max_ms < 200
        assert not monitor.client_limited
        assert monitor.p99_ms is not None

    def test_flags_when_a_sample_exceeds_threshold(self):
        """只要出现过一次超过阈值的延迟，就标记发压端可能饱和。"""
        monitor = ex.LoopLagMonitor()
        for lag in (3.0, 5.0, 4.0):
            monitor.record(lag)
        assert not monitor.client_limited
        monitor.record(250.0)
        assert monitor.client_limited
        assert monitor.max_ms == 250.0

    def test_p99_uses_recent_samples_only(self):
        monitor = ex.LoopLagMonitor()
        for i in range(300):
            monitor.record(float(i % 100))  # 0..99 各三次
        # nearest-rank：第 ceil(300 × 0.99) = 297 个；升序里 0..97 占 294 个位置，接着是 98
        assert monitor.p99_ms == 98.0
        # 有界：塞满后只保留最近 300 个
        for _ in range(300):
            monitor.record(1.0)
        assert len(monitor._recent) == 300
        assert monitor.p99_ms == 1.0
        assert monitor.max_ms == 99.0  # 最大值不随样本滚出而回落：它记录的是「出现过」

    def test_snapshot_merges_lag_into_executor_info(self):
        monitor = ex.LoopLagMonitor()
        monitor.record(12.5)
        base = ex.ExecutorInfo(hostname="h", pid=7, version="v", pool_size=10)
        merged = monitor.snapshot(base)
        assert merged.hostname == "h" and merged.pid == 7
        assert merged.loop_lag_p99_ms == 12.5
        assert merged.loop_lag_max_ms == 12.5
        assert base.loop_lag_p99_ms is None  # 不改原对象

    async def test_run_measures_real_sleep_drift(self):
        """run() 确实在量：跑过之后有样本、最大值不为负。"""
        monkeypatch_period = ex.LoopLagMonitor.PERIOD_SECONDS
        try:
            ex.LoopLagMonitor.PERIOD_SECONDS = 0.02
            monitor = ex.LoopLagMonitor()
            task = asyncio.ensure_future(monitor.run())
            await asyncio.sleep(0.3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert len(monitor._recent) >= 5
            assert monitor.max_ms >= 0.0
        finally:
            ex.LoopLagMonitor.PERIOD_SECONDS = monkeypatch_period


def test_connection_pool_formula():
    assert ex.connection_pool_size(4) == 16
    assert ex.connection_pool_size(1) == 10


def test_schedule_from_config():
    fixed = BenchmarkConfig.model_validate(_config(fixed={"concurrency": 6, "duration_seconds": 30}))
    schedule = ex.build_schedule(fixed)
    assert schedule.stage_at(0).concurrency == 6
    assert schedule.stage_at(30_000) is None
    assert fixed.planned_duration_seconds == 30
