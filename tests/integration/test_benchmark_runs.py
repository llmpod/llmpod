"""基准测试停止 / 删除 / 查询 / 报告素材。"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.benchmark.contract import BenchmarkInterval, IntervalStats, RequestSample
from llmpod.apps.manager.benchmark.stats import RunCollector
from llmpod.core.exceptions import Conflict, NotFound
from llmpod.apps.manager.benchmark.models import BenchmarkRun
from llmpod.apps.manager.benchmark import benchmark_service as svc
from tests.integration._fakes import FakeSession


def _run(run_id: int = 1, status: str = "running", **overrides) -> BenchmarkRun:
    fields = dict(
        id=run_id,
        created_by_username="admin",
        mode="fixed",
        status=status,
        config={},
        model_snapshot={},
        statistics_version="v1",
    )
    return BenchmarkRun(**{**fields, **overrides})


def _window(sequence: int, revision: int = 0, requests: int = 0) -> dict:
    return BenchmarkInterval(
        sequence=sequence,
        revision=revision,
        start_ms=sequence * 10_000,
        end_ms=(sequence + 1) * 10_000,
        stats=IntervalStats(requests=requests),
    ).model_dump()


class TestStop:
    @pytest.mark.parametrize("status", ["queued"])
    async def test_queued_goes_straight_to_stopped(self, status):
        """还没起跑：直接 stopped，不留一个永远没人执行的 stopping。"""
        db = FakeSession()
        db.preload(_run(status=status))
        run, changed = await svc.stop_benchmark_run(db, 1)
        assert changed is True
        assert run.status == "stopped"
        assert run.finished_at is not None

    async def test_running_goes_to_stopping(self):
        db = FakeSession()
        db.preload(_run(status="running"))
        run, changed = await svc.stop_benchmark_run(db, 1)
        assert changed is True
        assert run.status == "stopping"
        assert run.finished_at is None  # 终态由执行器定稿时写

    @pytest.mark.parametrize("status", ["stopping", "stopped", "completed", "failed"])
    async def test_other_statuses_are_returned_unchanged(self, status):
        """重复停止不报错，也不声称改了状态——路由层据此不再通知执行器。"""
        db = FakeSession()
        db.preload(_run(status=status))
        run, changed = await svc.stop_benchmark_run(db, 1)
        assert changed is False
        assert run.status == status

    async def test_missing_run(self):
        with pytest.raises(NotFound):
            await svc.stop_benchmark_run(FakeSession(), 99)


class TestStopRaceWithExecutor:
    """停止请求读到状态之后、写之前，执行器在另一个事务里改了这一行。

    停止必须是条件更新：读到的是旧状态时一个行都不能改。否则执行器刚写好的终态会被
    覆盖回 stopping——那时执行器已经退出，没人再推进，要等看门狗把一次正常完成的测试
    误标成「执行器卡死」，期间还挡住所有新测试的创建。
    """

    @staticmethod
    def _read_snapshot_then_store_becomes(status_in_store: str) -> FakeSession:
        """被测代码读到的是 running（读那一刻的快照），但库里的行已是 ``status_in_store``。

        钩子必须返回一个**副本**：直接改 store 里那个对象的话，被测代码手里的引用跟着变，
        它读到的就不再是「旧状态」——旧实现也会因此走对分支，用例就守不住任何东西。
        """
        db = FakeSession()
        db.preload(_run(status="running"))
        snapshot = _run(status="running")
        # 让副本的 id 与库里那行对得上（后续按 id 的条件更新要能定位到它）
        snapshot.id = 1

        async def get_returns_stale_snapshot(cls, pk, **kwargs):
            # 执行器的事务在本事务读完之后提交
            db.all(BenchmarkRun)[0].status = status_in_store
            return snapshot

        db.get = get_returns_stale_snapshot
        return db

    @pytest.mark.parametrize("final_status", ["completed", "stopped", "failed"])
    async def test_terminal_state_written_by_executor_is_not_overwritten(self, final_status):
        db = self._read_snapshot_then_store_becomes(final_status)
        _snapshot, changed = await svc.stop_benchmark_run(db, 1)
        assert changed is False, "执行器已写终态，停止不得声称改了状态"
        assert db.all(BenchmarkRun)[0].status == final_status, "库里的终态被停止请求覆盖了"

    async def test_queued_claimed_by_executor_is_stopped_as_running(self):
        """读到的是 queued、写之前被执行器领走：用户确实点了停止，应当接着置为 stopping。"""
        db = FakeSession()
        db.preload(_run(status="running"))  # 库里：执行器刚领走
        snapshot = _run(status="queued")  # 本事务读到的：还是排队中
        snapshot.id = 1

        async def get_returns_stale_snapshot(cls, pk, **kwargs):
            return snapshot

        async def refresh_rereads_the_row(obj, *args, **kwargs):
            # 对齐真实 session：refresh 用库里的当前值覆盖对象属性。条件更新没改到行之后，
            # 被测代码靠它看到最新状态，再决定走哪个分支
            stored = db.all(BenchmarkRun)[0]
            obj.status = stored.status

        db.get = get_returns_stale_snapshot
        db.refresh = refresh_rereads_the_row
        _run_returned, changed = await svc.stop_benchmark_run(db, 1)
        assert changed is True
        assert db.all(BenchmarkRun)[0].status == "stopping"

    async def test_never_sends_an_update_guarded_only_by_id(self):
        """发出的每条 UPDATE 都必须带状态条件——只按 id 定位就会覆盖别的事务写的结果。"""
        statements: list[object] = []
        db = FakeSession()
        db.preload(_run(status="running"))
        original_execute = db.execute

        async def recording_execute(stmt):
            statements.append(stmt)
            return await original_execute(stmt)

        db.execute = recording_execute
        await svc.stop_benchmark_run(db, 1)
        assert len(statements) == 1
        where_sql = str(statements[0].whereclause.compile(compile_kwargs={"literal_binds": True}))
        assert "benchmark_run.status" in where_sql, f"UPDATE 的 WHERE 里没有状态条件: {where_sql}"


class TestDelete:
    @pytest.mark.parametrize("status", ["completed", "stopped", "failed"])
    async def test_terminal_runs_can_be_deleted(self, status):
        db = FakeSession()
        db.preload(_run(status=status))
        await svc.delete_benchmark_run(db, 1)
        assert db.all(BenchmarkRun) == []

    @pytest.mark.parametrize("status", ["queued", "running", "stopping"])
    async def test_active_runs_cannot_be_deleted(self, status):
        """在跑的先停止再删：避免与执行器、看门狗抢着写状态。"""
        db = FakeSession()
        db.preload(_run(status=status))
        with pytest.raises(Conflict, match="先停止再删除"):
            await svc.delete_benchmark_run(db, 1)
        assert len(db.all(BenchmarkRun)) == 1

    async def test_missing_run_is_silently_ignored(self):
        await svc.delete_benchmark_run(FakeSession(), 42)  # 不抛


class TestIntervals:
    def _run_with_windows(self, *sequences: int) -> BenchmarkRun:
        return _run(timeline=[_window(s) for s in sequences])

    def test_all_windows_when_no_cursor(self):
        run = self._run_with_windows(0, 1, 2)
        assert [w.sequence for w in svc.intervals_of(run)] == [0, 1, 2]

    def test_cursor_returns_only_newer_windows_including_the_tail(self):
        """游标是「最后一个已关闭窗口」：尾窗序号大于它，每次都带回（可能带新 revision）。"""
        run = self._run_with_windows(0, 1, 2)
        assert [w.sequence for w in svc.intervals_of(run, after_sequence=1)] == [2]

    def test_cursor_at_the_end_returns_nothing(self):
        run = self._run_with_windows(0, 1, 2)
        assert svc.intervals_of(run, after_sequence=2) == []

    def test_empty_timeline(self):
        assert svc.intervals_of(_run(timeline=[])) == []

    def test_windows_are_parsed_into_typed_models(self):
        run = self._run_with_windows(0)
        window = svc.intervals_of(run)[0]
        assert isinstance(window, BenchmarkInterval)
        assert window.stats.requests == 0

    def test_stream_resumes_after_two_empty_windows(self):
        collector = RunCollector(window_ms=10_000)
        sample = RequestSample(request_uid="a", dispatch_ms=900)
        observe = collector.stream_observer(sample)
        observe(1000, 1)
        observe(2000, 10)
        observe(31_000, 20)
        run = _run(
            config={"stream": True},
            statistics_version="v3",
            timeline=[w.model_dump() for w in collector.timeline(32_000)],
        )
        windows = svc.intervals_of(run)
        assert [w.stats.live_avg_generation_speed for w in windows] == [10, 0, 0, 1]
        assert [w.stats.live_ttft_ms.p95 for w in windows] == [100, 0, 0, 0]
        assert [w.stats.live_output_tokens for w in windows] == [11, 0, 0, 20]
        assert svc.intervals_of(run, after_sequence=0) == windows[1:]
        assert run.timeline[1]["stats"]["live_avg_generation_speed"] is None
        assert run.timeline[1]["stats"]["live_ttft_ms"]["p95"] is None

        sample.first_content_ms = 1000
        sample.last_content_ms = 31_000
        sample.end_ms = 32_000
        sample.output_tokens = 31
        collector.record(sample)
        run.status = "completed"
        run.timeline = [w.model_dump() for w in collector.timeline(32_000)]
        report = svc.build_report(run)["intervals"]
        assert [w.stats.avg_generation_speed for w in report] == [0, 0, 0, 1]
        assert report[1].stats.ttft_ms.model_dump() == dict.fromkeys(("p50", "p90", "p95", "p99"), 0)
        assert report[1].stats.output_throughput == 1  # 保留成功请求跨窗摊分的吞吐量
        assert report[1].stats.success_rate is None
        assert report[1].stats.mean_total_ms is None
        assert report[-1].stats.ttft_ms.p95 == 100

    def test_missing_live_metrics_are_only_filled_for_snapshots_that_collect_them(self):
        run = _run(config={"stream": True}, statistics_version="v2", timeline=[_window(0)])
        legacy = svc.intervals_of(run)[0].stats
        assert legacy.live_ttft_ms is None
        assert legacy.live_avg_generation_speed is None
        assert legacy.output_throughput == 0

        run.statistics_version = "v3"
        current = svc.intervals_of(run)[0].stats
        assert current.live_ttft_ms.p95 == 0
        assert current.live_avg_generation_speed == 0

    def test_nonstream_and_zero_duration_windows_keep_missing_metrics(self):
        tail = {**_window(1), "end_ms": 10_000}
        for stream, window in [(False, _window(0)), (True, tail)]:
            run = _run(config={"stream": stream}, statistics_version="v3", timeline=[window])
            assert svc.intervals_of(run)[0].model_dump() == window


class TestProgress:
    def test_progress_comes_from_summary(self):
        assert svc.run_progress(_run(summary={"progress": 57})) == 57

    def test_no_summary_means_zero(self):
        assert svc.run_progress(_run(summary=None)) == 0

    def test_malformed_progress_means_zero(self):
        assert svc.run_progress(_run(summary={"progress": "soon"})) == 0


class TestReport:
    def test_report_contains_everything_the_pdf_needs(self):
        run = _run(status="completed", timeline=[_window(0, requests=5)], summary={"requests": 5})
        report = svc.build_report(run)
        assert report["run"] is run
        assert [w.sequence for w in report["intervals"]] == [0]
        assert len(report["definitions"]) >= 8
        assert report["incomplete"] is False
        assert report["incomplete_reason"] is None

    def test_stopped_report_is_complete(self):
        """停止的 run 收到的样本都在，不算「数据不完整」。"""
        report = svc.build_report(_run(status="stopped"))
        assert report["incomplete"] is False

    def test_failed_report_is_marked_incomplete_with_reason(self):
        """失败的 run 丢了最后一次落库之后的增量，报告标注不完整并给出原因。"""
        report = svc.build_report(
            _run(status="failed", error_kind="executor_lost", error_message="控制平面重启，执行中断")
        )
        assert report["incomplete"] is True
        assert report["incomplete_reason"] == "控制平面重启，执行中断"

    def test_definitions_explain_each_metric(self):
        names = {d.name for d in svc.build_report(_run())["definitions"]}
        assert {"首 Token 延迟 TTFT", "TTFT 百分位", "平均生成速度", "输出吞吐量", "成功率"} <= names


class TestListRuns:
    async def test_list_is_newest_first_with_total(self):
        db = FakeSession()
        for run_id in (1, 2, 3):
            db.preload(_run(run_id=run_id, status="completed"))
        rows, total = await svc.list_benchmark_runs(db, page=1, page_size=2)
        assert total == 3
        assert [r.id for r in rows] == [3, 2]
