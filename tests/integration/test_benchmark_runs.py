"""基准测试停止 / 删除 / 查询 / 报告素材。"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.benchmark.contract import BenchmarkInterval, IntervalStats
from llmpod.core.exceptions import Conflict, NotFound
from llmpod.models import BenchmarkRun
from llmpod.services import benchmark_service as svc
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
