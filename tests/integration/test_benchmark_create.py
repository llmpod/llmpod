"""基准测试创建：校验顺序 / 幂等 / 互斥 / 冻结配置 / 快照。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

import llmpod.app  # noqa: F401  从应用入口导入，避开直接导入 out_models 时的既有循环依赖
from llmpod.apps.manager.benchmark.contract import (
    AgentConfig,
    BenchmarkConfig,
    BenchmarkModelSnapshot,
    CreateBenchmarkRunRequest,
)
from llmpod.apps.webserver.schemas.out_models import BenchmarkRunDetailOut, BenchmarkRunOut
from llmpod.core.exceptions import Conflict, LLMPodValidationError
from llmpod.apps.manager.benchmark.models import BenchmarkRun
from llmpod.models import ModelEndpoint, Route, RouteBinding
from llmpod.apps.manager.benchmark import benchmark_service as svc
from tests.integration._fakes import FakeSession

ACTOR = {"created_by_user_id": 5, "created_by_username": "admin"}


def _seed_route(db: FakeSession, *, route_id: int = 1, endpoint_ids=(11,), **route_overrides) -> None:
    fields = dict(
        id=route_id,
        name="bench-target",
        status="published",
        model_type="llm",
        context_length=32768,
        failover_enabled=True,
        failover_max_retries=2,
        tags=[],
    )
    db.preload(Route(**{**fields, **route_overrides}))
    for index, endpoint_id in enumerate(endpoint_ids):
        db.preload(
            RouteBinding(id=index + 1, route_id=route_id, endpoint_id=endpoint_id, weight=1, priority=0, enabled=True)
        )
        db.preload(
            ModelEndpoint(
                id=endpoint_id,
                name=f"ep-{endpoint_id}",
                engine_type="external",
                protocol="openai",
                api_base="https://x/v1",
                served_model="m",
                context_window=None,
                health_status="healthy",
                enabled=True,
            )
        )


def _body(mode: str = "fixed", **overrides) -> CreateBenchmarkRunRequest:
    fields = dict(model_id=1, mode=mode, input_tokens=1000, max_output_tokens=256)
    if mode == "fixed":
        fields["fixed"] = {"concurrency": 4, "duration_seconds": 60}
    return CreateBenchmarkRunRequest(**{**fields, **overrides})


async def _create(db, body=None, **kwargs):
    return await svc.create_benchmark_run(db, body=body or _body(), **ACTOR, **kwargs)


class TestHappyPath:
    async def test_creates_queued_run_with_frozen_config_and_snapshot(self):
        db = FakeSession()
        _seed_route(db)
        run, created = await _create(db)
        assert created is True
        assert run.status == "queued"
        assert run.mode == "fixed"
        assert run.created_by_user_id == 5 and run.created_by_username == "admin"
        assert run.planned_duration_seconds == 60
        assert run.planned_requests is None
        assert run.summary is None
        # 冻结的配置能按契约原样读回
        config = BenchmarkConfig.model_validate(run.config)
        assert config.fixed.concurrency == 4
        assert config.timeouts.pool_size == 2 * 4 + 8
        assert config.timeouts.request_seconds == 600.0
        assert config.loadgen.generator_version == "g2"
        snapshot = BenchmarkModelSnapshot.model_validate(run.model_snapshot)
        assert snapshot.route_id == 1 and snapshot.bindings[0].benchmarkable is True
        assert snapshot.gateway.upstream_ttfb_timeout_seconds == 300.0

    async def test_ramp_planned_duration_counts_all_stages(self):
        db = FakeSession()
        _seed_route(db)
        body = CreateBenchmarkRunRequest(
            model_id=1, mode="ramp", ramp={"start": 4, "step": 6, "max": 17, "stage_seconds": 30}
        )
        run, _ = await _create(db, body=body)
        assert run.mode == "ramp"
        assert run.planned_duration_seconds == 4 * 30  # 4 / 10 / 16 / 17 四个阶段

    async def test_executor_timeouts_come_from_settings(self, monkeypatch):
        db = FakeSession()
        _seed_route(db)
        monkeypatch.setattr(svc.settings, "benchmark_client_read_timeout_seconds", 123.0)
        run, _ = await _create(db)
        assert BenchmarkConfig.model_validate(run.config).timeouts.read_seconds == 123.0


class TestDisabled:
    async def test_disabled_switch_rejects(self, monkeypatch):
        monkeypatch.setattr(svc.settings, "benchmark_enabled", False)
        with pytest.raises(LLMPodValidationError, match="未开启"):
            await _create(FakeSession())


class TestAgentMode:
    """Coding Agent：三种模式都已接入执行器，创建入口放行；计划值按公式算。"""

    async def test_agent_mode_can_be_created(self):
        db = FakeSession()
        _seed_route(db)
        body = CreateBenchmarkRunRequest(model_id=1, mode="agent", agent={"sessions": 2})
        run, created = await _create(db, body=body)
        assert created is True
        assert run.mode == "agent" and run.status == "queued"

    def test_default_agent_plan_is_150_requests(self):
        """默认配置（10 会话 × 5 轮 × (2 次往返 + 1)）= 150 次请求、100 次工具执行。"""
        agent = AgentConfig()
        assert agent.planned_requests == 150
        assert agent.planned_tool_executions == 100

    def test_agent_plan_with_tools_disabled_is_50(self):
        agent = AgentConfig(tools={"enabled": False})
        assert agent.planned_requests == 50
        assert agent.planned_tool_executions == 0

    def test_agent_plan_ignores_concurrency(self):
        """并发会话数不进计划总量的式子。"""
        for concurrency in (1, 2, 10):
            assert AgentConfig(concurrency=concurrency).planned_requests == 150

    async def test_created_agent_run_stores_planned_requests_not_duration(self):
        db = FakeSession()
        _seed_route(db)
        body = CreateBenchmarkRunRequest(
            model_id=1, mode="agent", agent={"sessions": 4, "turns": 3, "tools": {"round_trips": 1}}
        )
        run, _ = await _create(db, body=body)
        assert run.planned_requests == 4 * 3 * 2
        assert run.planned_duration_seconds is None  # 请求总数取决于模型速度，没有计划时长

    async def test_fixed_run_stores_planned_duration_not_requests(self):
        db = FakeSession()
        _seed_route(db)
        run, _ = await _create(db, _body(fixed={"concurrency": 2, "duration_seconds": 45}))
        assert run.planned_duration_seconds == 45
        assert run.planned_requests is None


class TestModelChecks:
    async def test_missing_route(self):
        """模型不存在与未发布、类别不支持同属创建校验，同用 VALIDATION_ERROR。"""
        with pytest.raises(LLMPodValidationError, match="模型不存在"):
            await _create(FakeSession())

    async def test_unpublished_route(self):
        db = FakeSession()
        _seed_route(db, status="unpublished")
        with pytest.raises(LLMPodValidationError, match="未发布"):
            await _create(db)

    async def test_non_chat_category_route_rejected(self):
        """embedding 没有 chat/completions 端点，压不到，按类别拒绝。"""
        db = FakeSession()
        _seed_route(db, model_type="embedding")
        with pytest.raises(LLMPodValidationError, match="只支持文本模型和多模态模型"):
            await _create(db)

    async def test_multimodal_route_accepted(self):
        """多模态与文本同属生成类，都有 openai chat 端点，创建校验要放行。"""
        db = FakeSession()
        _seed_route(db, model_type="multimodal")
        run, created = await _create(db)
        assert created is True
        snapshot = BenchmarkModelSnapshot.model_validate(run.model_snapshot)
        assert snapshot.model_type == "multimodal"

    async def test_no_benchmarkable_endpoint(self):
        """端点不是 openai 协议：如实拒绝。"""
        db = FakeSession()
        _seed_route(db)
        db._store[ModelEndpoint][11].protocol = "anthropic"
        with pytest.raises(LLMPodValidationError, match="没有可用的 openai 协议端点"):
            await _create(db)


class TestContextCapacity:
    async def test_input_plus_output_over_limit(self):
        db = FakeSession()
        _seed_route(db, context_length=2000)
        with pytest.raises(LLMPodValidationError, match="超过该模型的上下文上限 2000"):
            await _create(db, _body(input_tokens=1900, max_output_tokens=256))

    async def test_limit_minus_template_reserve_is_allowed(self):
        """输入 + 输出 + 模板余量 恰好等于上限：放行。"""
        reserve = svc.CHAT_TEMPLATE_RESERVE_TOKENS
        db = FakeSession()
        _seed_route(db, context_length=2000)
        run, _ = await _create(db, _body(input_tokens=1800, max_output_tokens=200 - reserve))
        assert run.status == "queued"

    async def test_one_token_past_reserve_is_rejected(self):
        """比上一条多 1 个 token：拦住。边界精确到 1 个 token。"""
        reserve = svc.CHAT_TEMPLATE_RESERVE_TOKENS
        db = FakeSession()
        _seed_route(db, context_length=2000)
        with pytest.raises(LLMPodValidationError, match="聊天模板"):
            await _create(db, _body(input_tokens=1800, max_output_tokens=200 - reserve + 1))

    async def test_exactly_at_limit_is_rejected_because_of_template_overhead(self):
        """输入 + 输出 恰好等于上限：拦住。

        引擎校验的是「实际 prompt + 输出上限 ≤ 上限」，实际 prompt 还包含聊天模板的固定
        开销（角色标记、分隔符、生成提示）。恰好贴线的配置会被这部分顶过线，引擎对每个
        请求都回 400——真机上实测过，所以创建时就要拦下来，错误信息说明原因。
        """
        db = FakeSession()
        _seed_route(db, context_length=2000)
        with pytest.raises(LLMPodValidationError, match="聊天模板约 .* token 的开销后超过"):
            await _create(db, _body(input_tokens=1800, max_output_tokens=200))

    async def test_small_input_with_huge_output_is_rejected_too(self):
        """小输入 + 大输出同样受限：输出上限本身就要占上下文。"""
        db = FakeSession()
        _seed_route(db, context_length=2000)
        with pytest.raises(LLMPodValidationError, match="聊天模板"):
            await _create(db, _body(input_tokens=16, max_output_tokens=1984))

    async def test_agent_tool_round_trips_count_against_the_limit(self):
        """agent 模式：第一轮内工具往返累积进历史的体积也要算。

        真机上见过：「输入 1000 + 每次工具返回 1000」在 2048 上下文的模型上能建出来，
        但每个会话都死在第一次工具往返之后（run 34/45）。只校验单请求会漏掉这部分。
        """
        db = FakeSession()
        _seed_route(db, context_length=2048)
        with pytest.raises(LLMPodValidationError, match="第一轮工具往返"):
            await _create(
                db,
                _body(
                    mode="agent",
                    input_tokens=1000,
                    max_output_tokens=256,
                    agent={"tools": {"enabled": True, "round_trips": 2, "result_tokens": 1000}},
                ),
            )

    async def test_agent_with_small_tool_results_fits(self):
        """工具返回足够小：第一轮放得下就放行。"""
        db = FakeSession()
        _seed_route(db, context_length=2048)
        run, _ = await _create(
            db,
            _body(
                mode="agent",
                input_tokens=200,
                max_output_tokens=100,
                agent={"tools": {"enabled": True, "round_trips": 2, "result_tokens": 100}},
            ),
        )
        assert run.status == "queued"

    async def test_agent_with_tools_disabled_uses_the_single_request_rule(self):
        """工具关闭：没有工具往返要累积，按单请求口径校验。"""
        db = FakeSession()
        _seed_route(db, context_length=2048)
        run, _ = await _create(
            db,
            _body(
                mode="agent",
                input_tokens=1600,
                max_output_tokens=256,
                agent={"tools": {"enabled": False}},
            ),
        )
        assert run.status == "queued"

    async def test_unregistered_limit_skips_the_check(self):
        """上下文上限未登记：不校验数值，报告里标注来源。"""
        db = FakeSession()
        _seed_route(db, context_length=None)
        run, _ = await _create(db, _body(input_tokens=128_000, max_output_tokens=16_000))
        assert BenchmarkModelSnapshot.model_validate(run.model_snapshot).executable_context is None


class TestSingleActive:
    @pytest.mark.parametrize("status", ["queued", "running", "stopping"])
    async def test_active_run_blocks_creation(self, status):
        db = FakeSession()
        _seed_route(db)
        db.preload(
            BenchmarkRun(
                id=9,
                created_by_username="x",
                mode="fixed",
                status=status,
                config={},
                model_snapshot={},
                statistics_version="v1",
            )
        )
        with pytest.raises(Conflict, match="已有基准测试正在运行"):
            await _create(db)

    @pytest.mark.parametrize("status", ["completed", "stopped", "failed"])
    async def test_terminal_runs_do_not_block(self, status):
        db = FakeSession()
        _seed_route(db)
        db.preload(
            BenchmarkRun(
                id=9,
                created_by_username="x",
                mode="fixed",
                status=status,
                config={},
                model_snapshot={},
                statistics_version="v1",
            )
        )
        run, created = await _create(db)
        assert created and run.status == "queued"


class TestIdempotency:
    async def test_same_key_returns_existing_run(self):
        db = FakeSession()
        _seed_route(db)
        first, created_first = await _create(db, idempotency_key="k1")
        again, created_again = await _create(db, idempotency_key="k1")
        assert created_first is True
        assert created_again is False
        assert again is first

    async def test_existing_run_is_returned_even_if_terminal(self):
        """幂等命中不校验模型状态——重复点击就是要拿回那一条，不是重新校验一遍。"""
        db = FakeSession()
        _seed_route(db, status="unpublished")
        existing = BenchmarkRun(
            id=7,
            created_by_username="x",
            mode="fixed",
            status="completed",
            config={},
            model_snapshot={},
            statistics_version="v1",
            idempotency_key="k2",
        )
        db.preload(existing)
        again, created = await _create(db, idempotency_key="k2")
        assert created is False and again is existing

    async def test_different_keys_create_separately_only_if_previous_ended(self):
        db = FakeSession()
        _seed_route(db)
        db.preload(
            BenchmarkRun(
                id=7,
                created_by_username="x",
                mode="fixed",
                status="stopped",
                config={},
                model_snapshot={},
                statistics_version="v1",
                idempotency_key="old",
            )
        )
        run, created = await _create(db, idempotency_key="new")
        assert created is True
        assert run.idempotency_key == "new"


class TestUniqueConstraintConflicts:
    """并发创建撞数据库唯一约束。

    服务层「先查有没有在跑的测试、有没有同键记录」在两个请求同时到达时都会通过，后
    提交的那个在 flush 时撞约束。这一层没有任何应用层检查挡在前面，只能靠把异常翻译
    成明确的结果：单活约束 → 冲突；幂等约束 → 按幂等命中返回对方刚建的那条。
    """

    @staticmethod
    def _db_flush_hits_constraint(constraint_name: str, *, winner: BenchmarkRun | None = None) -> FakeSession:
        """flush 时抛出带 ``constraint_name`` 的 IntegrityError，形状与 asyncpg 驱动给出的一致。

        ``winner`` 是「抢先提交的那个请求」建出来的行：抛约束之前先把它放进库，模拟对方
        的事务已经提交——被测代码 rollback 之后按键回查要能查到它。
        """
        from sqlalchemy.exc import IntegrityError

        db = FakeSession()
        _seed_route(db)

        class _AsyncpgError(Exception):
            # 类体不是闭包，取不到外层参数：约束名在构造时赋值
            def __init__(self, name: str):
                super().__init__(name)
                self.constraint_name = name

        def orig():
            error = IntegrityError("INSERT INTO benchmark_run ...", {}, None)
            error.orig = Exception("duplicate key value violates unique constraint")
            error.orig.__cause__ = _AsyncpgError(constraint_name)
            return error

        async def flush_then_unique_violation():
            # 不把本请求的行写进库：真实的 flush 在撞约束时这一行从未落库。若先写再抛，
            # 被测代码 rollback 后按键回查会查到它自己刚写的那行（桩的 rollback 不撤销已
            # flush 的行），用例就变成了同义反复
            if winner is not None:
                # 对方的事务已提交：这一行在库里可见
                db.preload(winner)
            raise orig()

        db.flush = flush_then_unique_violation
        return db

    async def test_single_active_conflict_is_reported_as_conflict(self):
        """两个请求同时通过「没有在跑的测试」检查：后提交的得到冲突，不是裸 500。"""
        db = self._db_flush_hits_constraint("uq_benchmark_run_single_active")
        with pytest.raises(Conflict, match="已有基准测试正在运行"):
            await _create(db)

    async def test_same_key_race_returns_the_run_the_other_request_created(self):
        """双击 / 传输层重试：后到的请求撞幂等键，按幂等命中返回对方建的那条。

        不能提示「换一个键」——换了键重发会再压一轮，恰好绕开幂等键要防的事。
        """
        winner = BenchmarkRun(
            id=7,
            created_by_username="x",
            mode="fixed",
            status="queued",
            config={},
            model_snapshot={},
            statistics_version="v1",
            idempotency_key="same-key",
        )
        db = self._db_flush_hits_constraint("uq_benchmark_run_idempotency_key", winner=winner)
        run, created = await _create(db, idempotency_key="same-key")
        assert created is False, "同键并发不是新建，不能让调用方以为又发了一轮"
        assert run is winner

    async def test_same_key_race_without_visible_row_is_a_conflict(self):
        """撞了幂等约束却查不到那一行（不应发生）：如实报冲突，不返回 None、不裸抛。"""
        db = self._db_flush_hits_constraint("uq_benchmark_run_idempotency_key")
        with pytest.raises(Conflict):
            await _create(db, idempotency_key="same-key")

    async def test_unknown_constraint_is_reraised_unchanged(self):
        """不认识的约束原样上抛：由全局错误处理兜底，不被误报成这两种业务冲突之一。"""
        from sqlalchemy.exc import IntegrityError

        db = self._db_flush_hits_constraint("ck_benchmark_run_mode")
        with pytest.raises(IntegrityError):
            await _create(db)

    async def test_constraint_name_is_read_from_the_asyncpg_cause(self):
        """约束名从 ``orig.__cause__`` 上取——取错位置时所有冲突都会退化成裸 500。"""
        from sqlalchemy.exc import IntegrityError

        class _AsyncpgError(Exception):
            constraint_name = "uq_benchmark_run_single_active"

        error = IntegrityError("stmt", {}, None)
        error.orig = Exception("duplicate key")
        error.orig.__cause__ = _AsyncpgError()
        assert svc._constraint_name_of(error) == "uq_benchmark_run_single_active"

    async def test_constraint_name_is_none_when_the_shape_is_unexpected(self):
        from sqlalchemy.exc import IntegrityError

        assert svc._constraint_name_of(IntegrityError("stmt", {}, None)) is None


class TestCreatedRunIsSerializable:
    """创建接口 flush 后直接把 run 序列化成响应：必须拿得出完整的形状。"""

    async def test_fresh_run_serializes_into_the_out_model(self):
        """刚创建的 run（时间戳已有、summary 还没有）能按 Out 模型序列化，且不暴露幂等键。"""
        db = FakeSession()
        _seed_route(db)
        run, _ = await _create(db, idempotency_key="hidden")
        # 真实库里由 server_default 生成并随 flush 读回；FakeSession 不模拟这一步，这里补上
        run.created_at = datetime(2026, 11, 26, tzinfo=timezone.utc)
        run.updated_at = run.created_at
        dumped = BenchmarkRunOut.model_validate(run).model_dump()
        assert dumped["status"] == "queued"
        assert dumped["summary"] is None
        assert dumped["config"]["fixed"]["concurrency"] == 4
        assert "idempotency_key" not in dumped

    def test_base_out_does_not_carry_the_time_windows(self):
        """基础 Out 不带时间窗口：它也是列表的行模型，带上窗口每行多出几十 KB。

        窗口只经详情与报告的 ``intervals`` 字段给一次，不在同一份响应里出现两遍。
        """
        assert "timeline" not in BenchmarkRunOut.model_fields
        assert "intervals" not in BenchmarkRunOut.model_fields
        assert "intervals" in BenchmarkRunDetailOut.model_fields

    async def test_timeline_is_an_empty_list_not_none_right_after_creation(self):
        """列上的 default=list 不回填到对象上——创建时必须显式给空数组。"""
        db = FakeSession()
        _seed_route(db)
        run, _ = await _create(db)
        assert run.timeline == []
