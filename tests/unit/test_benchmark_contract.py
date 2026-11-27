"""基准测试契约模型：取值范围 / 交叉约束 / 模式分支互斥 / 冻结配置补全 / 百分位。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from llmpod.apps.manager.benchmark.contract import (
    BenchmarkConfig,
    CreateBenchmarkRunRequest,
    ExecutorTimeouts,
    LoadgenSpec,
    RampConfig,
    nearest_rank,
)

TIMEOUTS = ExecutorTimeouts(connect_seconds=10, read_seconds=300, request_seconds=600, pool_size=36)
LOADGEN = LoadgenSpec(generator_version="v1", seed=7, token_estimate="ascii 4 字符≈1 token")


def _ramp_request(**overrides) -> CreateBenchmarkRunRequest:
    fields = {"model_id": 42, "mode": "ramp", "ramp": {"start": 4, "step": 4, "max": 32, "stage_seconds": 30}}
    return CreateBenchmarkRunRequest(**{**fields, **overrides})


class TestRampStages:
    """阶梯序列：末尾必须包含上限。"""

    def test_grid_lands_on_max(self):
        assert RampConfig(start=4, step=4, max=32).stage_concurrencies() == [4, 8, 12, 16, 20, 24, 28, 32]

    def test_off_grid_appends_max(self):
        """产品文档给出的例子：4 / 6 / 17 → 4, 10, 16, 17。"""
        assert RampConfig(start=4, step=6, max=17).stage_concurrencies() == [4, 10, 16, 17]

    def test_step_larger_than_range(self):
        assert RampConfig(start=4, step=100, max=32).stage_concurrencies() == [4, 32]

    def test_start_equals_max(self):
        assert RampConfig(start=8, step=4, max=8).stage_concurrencies() == [8]

    def test_max_below_start_rejected(self):
        with pytest.raises(ValidationError, match="不能低于起始并发"):
            RampConfig(start=10, step=4, max=8)

    def test_bounds(self):
        with pytest.raises(ValidationError):
            RampConfig(start=0)
        with pytest.raises(ValidationError):
            RampConfig(max=129)
        with pytest.raises(ValidationError):
            RampConfig(stage_seconds=601)


class TestRangeLimits:
    """取值上限按产品原型的交互约束。"""

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("input_tokens", 0),
            ("input_tokens", 128_001),
            ("max_output_tokens", 0),
            ("max_output_tokens", 16_001),
        ],
    )
    def test_common_fields_out_of_range(self, field, value):
        with pytest.raises(ValidationError):
            _ramp_request(**{field: value})

    def test_common_fields_at_limits_accepted(self):
        request = _ramp_request(input_tokens=128_000, max_output_tokens=16_000)
        assert request.input_tokens == 128_000

    def test_fixed_duration_bound(self):
        request = CreateBenchmarkRunRequest(model_id=1, mode="fixed", fixed={"duration_seconds": 3600})
        assert request.fixed.duration_seconds == 3600
        with pytest.raises(ValidationError):
            CreateBenchmarkRunRequest(model_id=1, mode="fixed", fixed={"duration_seconds": 3601})

    def test_agent_concurrency_not_above_sessions(self):
        with pytest.raises(ValidationError, match="并发会话数不能超过总会话数"):
            CreateBenchmarkRunRequest(model_id=1, mode="agent", agent={"sessions": 2, "concurrency": 3})

    def test_agent_sessions_bound(self):
        with pytest.raises(ValidationError):
            CreateBenchmarkRunRequest(model_id=1, mode="agent", agent={"sessions": 1001})

    def test_unknown_fields_rejected(self):
        with pytest.raises(ValidationError):
            _ramp_request(some_future_option=True)


class TestBranchExclusivity:
    """只允许与 mode 对应的分支；给了别的分支直接校验失败，不静默忽略。"""

    def test_ramp_with_fixed_branch_rejected(self):
        with pytest.raises(ValidationError, match="不接受参数分支"):
            _ramp_request(fixed={"concurrency": 4})

    def test_fixed_with_agent_branch_rejected(self):
        with pytest.raises(ValidationError, match="不接受参数分支"):
            CreateBenchmarkRunRequest(model_id=1, mode="fixed", agent={"sessions": 2})

    def test_matching_branch_accepted(self):
        request = _ramp_request()
        assert request.ramp is not None and request.ramp.max == 32

    def test_matching_branch_may_be_omitted(self):
        """分支可省略，冻结时补默认值。"""
        request = CreateBenchmarkRunRequest(model_id=1, mode="fixed")
        assert request.fixed is None

    def test_unknown_mode_rejected(self):
        with pytest.raises(ValidationError):
            _ramp_request(mode="stress")


class TestFrozenConfig:
    """创建请求 → 冻结配置：补服务端字段、按模式补默认分支。"""

    def test_missing_branch_filled_with_defaults(self):
        config = BenchmarkConfig.from_request(
            CreateBenchmarkRunRequest(model_id=1, mode="fixed"), timeouts=TIMEOUTS, loadgen=LOADGEN
        )
        assert config.fixed.concurrency == 1
        assert config.fixed.duration_seconds == 120
        assert config.ramp is None and config.agent is None

    def test_timeouts_and_loadgen_are_frozen(self):
        config = BenchmarkConfig.from_request(_ramp_request(), timeouts=TIMEOUTS, loadgen=LOADGEN)
        assert config.timeouts.request_seconds == 600
        assert config.loadgen.seed == 7

    def test_client_cannot_inject_executor_fields(self):
        """超时与负载构造参数不接受客户端指定。"""
        with pytest.raises(ValidationError):
            _ramp_request(timeouts=TIMEOUTS.model_dump())

    def test_round_trip_through_json(self):
        """冻结配置落库再读回不变。"""
        config = BenchmarkConfig.from_request(_ramp_request(), timeouts=TIMEOUTS, loadgen=LOADGEN)
        restored = BenchmarkConfig.model_validate(config.model_dump())
        assert restored == config

    def test_target_concurrency_per_mode(self):
        ramp = BenchmarkConfig.from_request(_ramp_request(), timeouts=TIMEOUTS, loadgen=LOADGEN)
        fixed = BenchmarkConfig.from_request(
            CreateBenchmarkRunRequest(model_id=1, mode="fixed", fixed={"concurrency": 7}),
            timeouts=TIMEOUTS,
            loadgen=LOADGEN,
        )
        agent = BenchmarkConfig.from_request(
            CreateBenchmarkRunRequest(model_id=1, mode="agent", agent={"concurrency": 3}),
            timeouts=TIMEOUTS,
            loadgen=LOADGEN,
        )
        assert ramp.target_concurrency == 32
        assert fixed.target_concurrency == 7
        assert agent.target_concurrency == 3

    def test_planned_values_per_mode(self):
        """固定并发 / 阶梯只有计划时长；Coding Agent 只有计划请求数。"""
        # 默认阶梯：start=4 step=4 max=32 → [4, 8, 12, 16, 20, 24, 28, 32] 共 8 个阶段 × 30 秒
        ramp = BenchmarkConfig.from_request(_ramp_request(), timeouts=TIMEOUTS, loadgen=LOADGEN)
        fixed = BenchmarkConfig.from_request(
            CreateBenchmarkRunRequest(model_id=1, mode="fixed", fixed={"concurrency": 7, "duration_seconds": 45}),
            timeouts=TIMEOUTS,
            loadgen=LOADGEN,
        )
        agent = BenchmarkConfig.from_request(
            CreateBenchmarkRunRequest(model_id=1, mode="agent", agent={"concurrency": 3}),
            timeouts=TIMEOUTS,
            loadgen=LOADGEN,
        )
        assert ramp.planned_duration_seconds == 8 * 30
        assert ramp.planned_requests is None
        assert fixed.planned_duration_seconds == 45
        assert fixed.planned_requests is None
        assert agent.planned_duration_seconds is None
        assert agent.planned_requests == 150  # 默认 10 会话 × 5 轮 × (2 次往返 + 1)

    def test_ramp_planned_duration_counts_appended_max_stage(self):
        """上限不在步长网格上时补了一个阶段，计划时长要把它算进去。"""
        config = BenchmarkConfig.from_request(
            CreateBenchmarkRunRequest(
                model_id=1, mode="ramp", ramp={"start": 4, "step": 6, "max": 17, "stage_seconds": 30}
            ),
            timeouts=TIMEOUTS,
            loadgen=LOADGEN,
        )
        assert config.planned_duration_seconds == 4 * 30  # [4, 10, 16, 17]


class TestNearestRank:
    """nearest-rank：第 ceil(N × p / 100) 个（1 起）。"""

    def test_empty_is_none(self):
        assert nearest_rank([], 50) is None

    def test_single_value(self):
        assert nearest_rank([12.0], 99) == 12.0

    def test_exact_rank_positions(self):
        values = [float(i) for i in range(1, 101)]  # 1..100
        assert nearest_rank(values, 50) == 50
        assert nearest_rank(values, 90) == 90
        assert nearest_rank(values, 95) == 95
        assert nearest_rank(values, 99) == 99

    def test_small_sample_rounds_up(self):
        """产品文档的验收例：两组样本量不同的阶段合并后按全部样本计算。"""
        assert nearest_rank([10.0, 20.0, 30.0, 40.0], 50) == 20.0
        assert nearest_rank([10.0, 20.0, 30.0, 40.0], 75) == 30.0
        assert nearest_rank([10.0, 20.0, 30.0, 40.0], 95) == 40.0

    def test_two_stage_merge_is_not_average_of_percentiles(self):
        """阶段 A 的 P95 与阶段 B 的 P95 的平均值，不等于合并样本的 P95。"""
        stage_a = [float(v) for v in range(1, 21)]  # 1..20，P95 = 19
        stage_b = [float(v) for v in range(101, 121)]  # 101..120，P95 = 119
        merged = sorted(stage_a + stage_b)  # 40 个，P95 = 第 38 个 = 118
        assert nearest_rank(stage_a, 95) == 19
        assert nearest_rank(stage_b, 95) == 119
        assert nearest_rank(merged, 95) == 118
        assert nearest_rank(merged, 95) != (19 + 119) / 2
