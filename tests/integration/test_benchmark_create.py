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
from llmpod.apps.webserver.schemas.out_models import BenchmarkRunOut
from llmpod.core.exceptions import Conflict, LLMPodValidationError
from llmpod.models import BenchmarkRun, ModelEndpoint, Route, RouteBinding
from llmpod.services import benchmark_service as svc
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
        """模型不存在与未发布、非文本模型同属创建校验，同用 VALIDATION_ERROR。"""
        with pytest.raises(LLMPodValidationError, match="模型不存在"):
            await _create(FakeSession())

    async def test_unpublished_route(self):
        db = FakeSession()
        _seed_route(db, status="unpublished")
        with pytest.raises(LLMPodValidationError, match="未发布"):
            await _create(db)

    async def test_non_text_route(self):
        db = FakeSession()
        _seed_route(db, model_type="embedding")
        with pytest.raises(LLMPodValidationError, match="不是文本模型"):
            await _create(db)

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
        assert dumped["timeline"] == []
        assert dumped["config"]["fixed"]["concurrency"] == 4
        assert "idempotency_key" not in dumped

    async def test_timeline_is_an_empty_list_not_none_right_after_creation(self):
        """列上的 default=list 不回填到对象上——创建时必须显式给空数组。"""
        db = FakeSession()
        _seed_route(db)
        run, _ = await _create(db)
        assert run.timeline == []
