"""基准测试全部 typed 契约：配置 / 模型快照 / 结果三类模型，管理端与执行器共用。

每个落库的 JSONB 列对应这里一个模型——写侧只写 ``model_dump()`` 的产物，读侧用
``model_validate`` 严格解析（未知字段拒绝），落库形状即模型定义：

- ``benchmark_run.config``         → :class:`BenchmarkConfig`
- ``benchmark_run.model_snapshot`` → :class:`BenchmarkModelSnapshot`
- ``benchmark_run.summary``        → :class:`BenchmarkSummary`
- ``benchmark_run.timeline``       → ``list[BenchmarkInterval]``
- ``benchmark_run.executor_info``  → :class:`ExecutorInfo`

创建请求 :class:`CreateBenchmarkRunRequest` 只含使用者可填的字段；冻结后的
:class:`BenchmarkConfig` 在其基础上补了执行器超时与负载构造参数（由服务端按当前
配置填入，不接受客户端指定）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

# 统计口径版本：随 run 落库、随报告返回。口径变更时递增，旧报告按其自带版本解释。
STATISTICS_VERSION = "v3"

# 使用者可填的数值（并发、时长、token 数、会话数、轮数、往返次数）不设上限，只要求至少为 1：
# 压多大的规模由使用者按被测模型的承受能力决定。真正起约束作用的是两处事实上的边界——
# 发压端自己的承载能力（事件循环饱和时汇总里标 client_limited），以及创建时
# 「输入 + 输出 + 聊天模板余量 ≤ 模型上下文上限」的校验。


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
class RampConfig(BaseModel):
    """阶梯压力：并发按 ``start, start+step, …`` 逐阶段抬高，末尾保证包含 ``max``。"""

    model_config = ConfigDict(extra="forbid")

    start: int = Field(4, ge=1, description="起始并发")
    step: int = Field(4, ge=1, description="每阶段增加的并发")
    max: int = Field(32, ge=1, description="并发上限（末阶段）")
    stage_seconds: int = Field(30, ge=1, description="每阶段时长（秒）")

    @model_validator(mode="after")
    def _max_not_below_start(self) -> Self:
        if self.max < self.start:
            raise ValueError("阶梯并发上限（max）不能低于起始并发（start）")
        return self

    def stage_concurrencies(self) -> list[int]:
        """各阶段的目标并发序列。末尾若不在步长网格上，补一个等于 ``max`` 的阶段。

        例：start=4, step=6, max=17 → ``[4, 10, 16, 17]``。
        """
        stages = list(range(self.start, self.max + 1, self.step))
        if stages[-1] != self.max:
            stages.append(self.max)
        return stages


class FixedConfig(BaseModel):
    """固定并发：全程维持同一目标并发，直到计划时长结束。"""

    model_config = ConfigDict(extra="forbid")

    concurrency: int = Field(1, ge=1, description="目标并发")
    duration_seconds: int = Field(120, ge=1, description="计划时长（秒）")


class AgentToolsConfig(BaseModel):
    """Coding Agent 的工具往返：每轮前 N 次调用强制工具，最后一次取最终回答。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(True, description="是否启用工具往返")
    round_trips: int = Field(2, ge=1, description="每轮工具往返次数")
    result_tokens: int = Field(1000, ge=1, description="每次工具返回的目标 token 数")


class AgentThinkingConfig(BaseModel):
    """Coding Agent 的思考开关与思考等级。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(False, description="是否开启思考")
    effort: Literal["low", "medium", "high"] = Field("medium", description="思考等级（开启后生效）")


class AgentConfig(BaseModel):
    """Coding Agent：S 个会话、最多 C 个同时活跃，会话内轮次严格串行。"""

    model_config = ConfigDict(extra="forbid")

    sessions: int = Field(10, ge=1, description="总会话数")
    concurrency: int = Field(2, ge=1, description="同时活跃的会话数上限")
    turns: int = Field(5, ge=1, description="每个会话的轮数")
    tools: AgentToolsConfig = Field(default_factory=AgentToolsConfig, description="工具往返配置")
    prefix_cache: Literal["reuse", "vary"] = Field("reuse", description="前缀策略：reuse=连续 / vary=不连续")
    thinking: AgentThinkingConfig = Field(default_factory=AgentThinkingConfig, description="思考配置")

    @model_validator(mode="after")
    def _concurrency_not_above_sessions(self) -> Self:
        if self.concurrency > self.sessions:
            raise ValueError("并发会话数不能超过总会话数")
        return self

    @property
    def calls_per_turn(self) -> int:
        """每轮的模型调用数：N 次工具往返 + 1 次最终回答；工具关闭时只有最终回答。"""
        return (self.tools.round_trips if self.tools.enabled else 0) + 1

    @property
    def planned_requests(self) -> int:
        """计划模型请求数 = 会话 × 轮 × 每轮调用数。

        并发会话数不进这个式子：它只决定同时跑几个，不改变总量。默认配置（10 会话、
        5 轮、2 次往返）= 150 次请求；关工具后 50 次。创建时的计划值与执行器的进度
        分母都从这里取——公式只在这一个地方。
        """
        return self.sessions * self.turns * self.calls_per_turn

    @property
    def planned_tool_executions(self) -> int:
        """计划工具执行次数 = 会话 × 轮 × 每轮往返数（工具关闭时为 0）。默认配置 = 100。"""
        return self.sessions * self.turns * (self.tools.round_trips if self.tools.enabled else 0)


BenchmarkMode = Literal["ramp", "fixed", "agent"]


class _ConfigFields(BaseModel):
    """创建请求与冻结配置共有的使用者可填字段（含模式分支互斥校验）。"""

    model_config = ConfigDict(extra="forbid")

    model_id: int = Field(..., ge=1, description="已发布的文本 / 多模态模型 ID（→ route.id）")
    mode: BenchmarkMode = Field(..., description="测试模式：ramp / fixed / agent")
    input_tokens: int = Field(10000, ge=1, description="目标输入 token 数（按估算构造，实测以 usage 为准）")
    max_output_tokens: int = Field(512, ge=1, description="每次调用的输出 token 上限")
    stream: bool = Field(True, description="是否流式")
    ramp: RampConfig | None = Field(None, description="阶梯压力参数（仅 mode=ramp）")
    fixed: FixedConfig | None = Field(None, description="固定并发参数（仅 mode=fixed）")
    agent: AgentConfig | None = Field(None, description="Coding Agent 参数（仅 mode=agent）")

    @model_validator(mode="after")
    def _branch_matches_mode(self) -> Self:
        """模式分支互斥：只允许与 mode 对应的分支出现，其余分支给了即校验失败。

        隐藏的其他模式参数不应影响执行——静默忽略会让使用者以为改了参数，
        所以这里直接拒绝。缺省分支由 :meth:`BenchmarkConfig.from_request` 按模式补默认值。
        """
        given = set()
        if self.ramp is not None:
            given.add("ramp")
        if self.fixed is not None:
            given.add("fixed")
        if self.agent is not None:
            given.add("agent")
        expected = {self.mode}
        if given - expected:
            wrong = sorted(given - expected)
            raise ValueError(f"模式 {self.mode} 不接受参数分支: {wrong}（只允许 {self.mode}）")
        return self


class CreateBenchmarkRunRequest(_ConfigFields):
    """创建基准测试的请求体。extra="forbid" 继承自 _ConfigFields。"""


class ExecutorTimeouts(BaseModel):
    """执行器发压客户端的超时（秒）。由服务端按当前配置填入并随 run 冻结。"""

    model_config = ConfigDict(extra="forbid")

    connect_seconds: float = Field(..., gt=0, description="建连超时")
    read_seconds: float = Field(..., gt=0, description="流间空闲读超时")
    request_seconds: float = Field(..., gt=0, description="单请求总墙钟上限")
    pool_size: int = Field(..., ge=1, description="连接池上限（2 × 目标并发 + 8）")


class LoadgenSpec(BaseModel):
    """负载构造参数：构造器版本与随机种子入快照，同一配置可复现同一负载。"""

    model_config = ConfigDict(extra="forbid")

    generator_version: str = Field(..., description="负载构造器版本标识")
    seed: int = Field(..., ge=0, description="随机种子（0..2^32-1）")
    token_estimate: str = Field(..., description="token 估算口径说明（无 tokenizer 依赖时的启发式，报告据此标注估算）")


class BenchmarkConfig(_ConfigFields):
    """冻结后的完整配置（``benchmark_run.config`` 的形状）。extra="forbid" 继承自 _ConfigFields。"""

    timeouts: ExecutorTimeouts = Field(..., description="执行器超时")
    loadgen: LoadgenSpec = Field(..., description="负载构造参数")

    @property
    def target_concurrency(self) -> int:
        """发压需要支撑的最大并发（决定连接池大小）；阶梯取上限。"""
        if self.mode == "ramp":
            return self.ramp.max  # type: ignore[union-attr]  # 分支互斥校验已保证非空
        if self.mode == "fixed":
            return self.fixed.concurrency  # type: ignore[union-attr]  # 分支互斥校验已保证非空
        return self.agent.concurrency  # type: ignore[union-attr]  # 分支互斥校验已保证非空

    @property
    def planned_duration_seconds(self) -> int | None:
        """计划时长（秒，不含尾部排空）：固定并发与阶梯有；Coding Agent 没有计划时长。

        Coding Agent 的总时长取决于模型的响应速度，没有可预先算出的值，返回 None。
        创建时写入记录供报告展示计划值；执行器也用它算固定并发 / 阶梯的进度。
        """
        if self.mode == "fixed":
            return self.fixed.duration_seconds  # type: ignore[union-attr]  # 分支互斥校验已保证非空
        if self.mode == "ramp":
            # 阶段数 × 每阶段时长；分支互斥校验已保证 ramp 非空
            return len(self.ramp.stage_concurrencies()) * self.ramp.stage_seconds  # type: ignore[union-attr]
        return None

    @property
    def planned_requests(self) -> int | None:
        """计划请求数：只有 Coding Agent 有（会话 × 轮 × 每轮调用数）；其余模式没有精确计划值。

        固定并发 / 阶梯在计划时长内发多少请求取决于模型速度，返回 None。
        """
        if self.mode == "agent":
            return self.agent.planned_requests  # type: ignore[union-attr]  # 分支互斥校验已保证非空
        return None

    @classmethod
    def from_request(
        cls,
        request: CreateBenchmarkRunRequest,
        *,
        timeouts: ExecutorTimeouts,
        loadgen: LoadgenSpec,
    ) -> "BenchmarkConfig":
        """由创建请求补服务端字段，并按模式补上缺省分支，得到冻结配置。

        连接池大小由这里按目标并发算（2 × 目标并发 + 8），覆盖调用方传入的 ``pool_size``：
        目标并发要到缺省分支补齐之后才确定，调用方在构造超时那一刻还不知道它。
        """
        fields = request.model_dump()
        # 缺省的模式分支补成空字典（校验后得到该分支的默认值），逐模式显式写
        if request.mode == "ramp":
            fields["ramp"] = fields["ramp"] or {}
        elif request.mode == "fixed":
            fields["fixed"] = fields["fixed"] or {}
        else:
            fields["agent"] = fields["agent"] or {}
        # 先按补齐后的分支确定目标并发，再定连接池大小
        provisional = cls(**fields, timeouts=timeouts, loadgen=loadgen)
        pool_size = connection_pool_size(provisional.target_concurrency)
        return provisional.model_copy(update={"timeouts": timeouts.model_copy(update={"pool_size": pool_size})})


# ---------------------------------------------------------------------------
# 模型快照
# ---------------------------------------------------------------------------
class GatewayPolicySnapshot(BaseModel):
    """创建时网关对上游的超时与熔断配置。高并发下的失败往往由它们决定，报告据此归因。"""

    model_config = ConfigDict(extra="forbid")

    upstream_ttfb_timeout_seconds: float = Field(..., description="流式首字节墙钟上限（秒）")
    upstream_nonstream_timeout_seconds: float = Field(..., description="非流式整体墙钟上限（秒）")
    upstream_failure_threshold: int = Field(..., description="连续失败多少次触发端点冷却")
    upstream_cooldown_seconds: int = Field(..., description="端点冷却时长（秒）")
    affinity_enabled: bool = Field(..., description="会话亲和（前缀哈希选端点）是否开启")


class BenchmarkBindingSnapshot(BaseModel):
    """一条路由绑定的摘要（一个端点）。不含任何密钥。"""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    name: str = Field(..., description="端点展示名")
    protocol: str = Field(..., description="端点协议：openai | anthropic | responses")
    upstream_type: str = Field(..., description="上游流向：local | external")
    binding_enabled: bool = Field(..., description="路由绑定是否启用")
    endpoint_enabled: bool = Field(..., description="端点手动启用开关")
    # 装配时算好并冻结，不做派生属性：端点启停状态以后会变，历史报告必须读创建当时的快照
    benchmarkable: bool = Field(..., description="执行器能否打到这个端点：绑定启用 + 端点启用 + openai 协议")
    weight: int
    priority: int
    health_status: str = Field(..., description="端点健康：healthy | degraded | down")
    engine_type: str = Field(..., description="引擎类型；外部端点为 external")
    served_model: str = Field(..., description="该来源的模型名")
    context_window: int | None = Field(None, description="端点登记的上下文窗口（未登记为 null）")
    runtime_context: int | None = Field(None, description="本地部署的运行时上下文（引擎按它启动）；外部端点为 null")
    provider_name: str | None = Field(None, description="供应商名（外部端点）")
    capabilities: list[str] = Field(default_factory=list, description="端点能力标签（登记信息，纯展示）")
    deployment_id: str | None = Field(None, description="本地部署 ID（外部端点为 null）")


class GpuModelCount(BaseModel):
    """同一型号的 GPU 数量（按真实分配的设备标识去重计数）。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="GPU 型号")
    count: int = Field(..., ge=1, description="该型号的设备数")


class LocalDeploymentCard(BaseModel):
    """本地部署的汇总卡（模型信息卡的「本地部署」来源）。数字都是**部署级**汇总。"""

    model_config = ConfigDict(extra="forbid")

    deployment_id: str
    name: str = Field(..., description="部署名")
    status: str = Field(..., description="部署状态")
    engine: str = Field(..., description="推理引擎")
    cluster_id: int | None = Field(None, description="所属集群 ID")
    cluster_name: str | None = Field(None, description="所属集群名称（集群行缺失为 null）")
    ready_replicas: int = Field(..., ge=0, description="就绪副本数（status=serving）")
    total_replicas: int = Field(..., ge=0, description="副本总数")
    tp: int | None = Field(None, description="张量并行度（各引擎不一致时取第一个）")
    pp: int | None = Field(None, description="流水线并行度")
    ep: int | None = Field(None, description="专家并行度")
    max_model_len: int | None = Field(None, description="部署运行时上下文（spec.topology.max_model_len）")
    image: str | None = Field(None, description="推理镜像")
    image_tag: str | None = Field(None, description="镜像版本")
    gpu_models: list[GpuModelCount] = Field(default_factory=list, description="GPU 型号×数量（按部署全部分配统计）")
    vram_per_gpu_gb: list[float] = Field(default_factory=list, description="单卡显存容量（GB），各型号去重升序")
    allocated_vram_gb: float | None = Field(None, description="显存分配合计（GB）")
    node_hostnames: list[str] = Field(default_factory=list, description="所在节点主机名（去重）")
    endpoint_ids: list[int] = Field(default_factory=list, description="引用该部署的端点 ID")
    # 模型信息卡的展开项
    quantization: str | None = Field(None, description="量化方式")
    weight_format: str | None = Field(None, description="权重格式")
    size_gb: float | None = Field(None, description="权重大小（GB）")
    native_context: int | None = Field(None, description="模型原生上下文（登记信息）")


class BenchmarkModelSnapshot(BaseModel):
    """``benchmark_run.model_snapshot``：模型信息卡 + 路由绑定 + 网关策略，不含任何密钥。"""

    model_config = ConfigDict(extra="forbid")

    route_id: int
    name: str = Field(..., description="对外模型名")
    model_type: str = Field(..., description="模型类别")
    description: str | None = None
    tags: list[str] = Field(default_factory=list, description="能力标签（登记信息，纯展示）")
    source: Literal["local", "external", "mixed"] = Field(..., description="模型来源：本地部署 / 外部接入 / 混合")
    context_length: int | None = Field(None, description="发布配置的上下文长度（Route.context_length）")
    failover_enabled: bool = Field(..., description="选定端点失败后是否切换到其他成员")
    failover_max_retries: int = Field(..., description="failover 切换次数上限")
    bindings: list[BenchmarkBindingSnapshot] = Field(default_factory=list, description="路由绑定（每个端点一条）")
    deployments: list[LocalDeploymentCard] = Field(
        default_factory=list, description="本地部署卡（按部署去重；外部模型为空）"
    )
    executable_context: int | None = Field(
        None, description="可信上下文上限：发布配置与各端点登记值中的最小有值者；全部缺失为 null"
    )
    context_source: str = Field(
        ..., description="可信上下文上限的来源：发布配置 / 端点登记 / 发布配置与端点登记 / 未登记"
    )
    gateway: GatewayPolicySnapshot = Field(..., description="创建时网关对上游的超时与熔断配置")


# ---------------------------------------------------------------------------
# 结果：一次模型调用的完整响应（内存，驱动交给会话执行器用）
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ToolCall:
    """一次完整的工具调用（流式分片聚合之后，或非流式响应里直接取到的）。"""

    id: str
    name: str
    arguments: str  # JSON 文本；由会话执行器决定是否解析


@dataclass(slots=True)
class CallResult:
    """一次模型调用的完整响应。

    驱动在采样之外把响应内容攒在这里，交给 Coding Agent 的会话执行器决定下一步
    （解析工具调用、回填结果、继续推理）。固定并发 / 阶梯不需要它——那些模式只采样。
    """

    content: str = ""  # 回答文本
    reasoning: str = ""  # 思考内容
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict | None = None


# ---------------------------------------------------------------------------
# 结果：请求样本（内存，不落库）
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class RequestSample:
    """一次模型请求的采样记录。只在执行器内存里流转，聚合后即丢弃，不落库。

    计时四个偏移都是相对 run 起点的单调时钟毫秒数；``first_content_ms`` 在非流式
    或没有任何内容时为 None。
    """

    # 身份与归位
    request_uid: str
    stage_index: int | None = None
    session_index: int | None = None
    turn_index: int | None = None
    call_index: int | None = None
    is_tool_call: bool = False
    # 结果
    status: str = "succeeded"  # succeeded | failed | cancelled
    error_kind: str | None = (
        None  # http_status | timeout | connect | protocol | context_limit | tool_protocol | tool_truncated
    )
    http_status: int | None = None
    error_detail: str | None = None
    # 计时（相对 run 起点的毫秒偏移）
    dispatch_ms: float = 0.0
    first_content_ms: float | None = None
    last_content_ms: float | None = None
    end_ms: float = 0.0
    # 计量
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    usage_source: str = "missing"  # protocol | estimated | missing
    # 响应的客观特征（如实记录，报告据此说明「开关有效 / 无效」）
    finish_reason: str | None = None  # stop | length | tool_calls | …
    saw_reasoning: bool = False  # 流里是否出现过 reasoning 内容
    # 落点对账
    gateway_request_id: str | None = None

    @property
    def ttft_ms(self) -> float | None:
        if self.first_content_ms is None:
            return None
        return self.first_content_ms - self.dispatch_ms

    @property
    def total_ms(self) -> float | None:
        if self.status == "cancelled":
            return None
        return self.end_ms - self.dispatch_ms


# ---------------------------------------------------------------------------
# 结果：窗口统计与全程汇总
# ---------------------------------------------------------------------------
class Percentiles(BaseModel):
    """一组四分位（毫秒或 tok/s，由所在字段决定）。不可测时四项全为 null。"""

    model_config = ConfigDict(extra="forbid")

    p50: float | None = None
    p90: float | None = None
    p95: float | None = None
    p99: float | None = None


class IntervalStats(BaseModel):
    """一个时间窗口内的聚合。口径分三层（``STATISTIC_DEFINITIONS`` 同步说明）：

    - 请求数 / 延迟 / 成功率 / 每请求均值按**完成时刻**归窗（请求在哪窗结束就记在哪窗），
      不可测仍为 None，不产出假零；
    - 产出量按**区间分布**：输出 token 摊到成功请求的 decode 区间（首内容到结束），
      输入 / 缓存 token 记在派发窗（引擎 prefill 时消费）——长请求不再把产出全砸进
      完成窗，窗口数值反映引擎在该窗的真实消耗与产出；引擎该窗确实没产出已计量的
      token 时是 0（真零，不是 None）；
    - ``live_output_tokens`` 是实时层：内容增量到达即按估算口径折算入账，窗口关闭即
      定稿、不回填；最终失败 / 取消的请求在结束前已收到的部分照常保留（引擎确实吐了）。
    """

    model_config = ConfigDict(extra="forbid")

    requests: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    # 到达口径独立于成功请求的报告口径。旧快照缺少实时延迟和速度时不补零。
    live_ttft_ms: Percentiles | None = Field(None, description="本窗首次收到内容的请求的首 Token 延迟")
    live_avg_generation_speed: float | None = Field(None, description="本窗有内容到达的请求各自最新估算速度的均值")
    live_output_tokens: int = Field(
        0, ge=0, description="该窗内容增量到达即按估算折算的输出 token（实时层，含最终失败/取消请求已收到的部分）"
    )
    input_tokens_known: int = 0
    output_tokens_known: int = 0
    # 用量来自估算（上游没报 usage，按已收内容长度估）的成功请求数。估算值计入总量，
    # 靠这个数区分「实测」与「估算」——不把它包装成实测值。
    usage_estimated: int = Field(0, ge=0, description="用量为估算值的成功请求数")
    avg_input_tokens: float | None = None
    avg_output_tokens: float | None = None
    ttft_ms: Percentiles = Field(default_factory=Percentiles)
    avg_generation_speed: float | None = None
    output_throughput: float | None = None
    mean_total_ms: float | None = None
    success_rate: float | None = None


class BenchmarkInterval(BaseModel):
    """``benchmark_run.timeline`` 的一个元素：时间轴上的一窗 + 该窗的聚合。"""

    model_config = ConfigDict(extra="forbid")

    sequence: int = Field(..., ge=0, description="窗口序号（0 起，数组序即序号）")
    revision: int = Field(..., ge=0, description="尾窗刷新、封窗和已关闭窗回填时递增，终态后冻结")
    start_ms: int = Field(..., ge=0, description="窗口起点（相对 run 起点的毫秒偏移）")
    end_ms: int = Field(..., ge=0, description="窗口终点（毫秒偏移；尾窗按真实长度）")
    stage_index: int | None = Field(None, description="所属阶梯阶段（非阶梯为 null）")
    target_concurrency: int | None = Field(None, description="该窗的目标并发")
    active_conversations_peak: int = Field(0, ge=0, description="窗口内同时活跃会话数峰值")
    stats: IntervalStats = Field(default_factory=IntervalStats)


class EndpointLanding(BaseModel):
    """一个端点接住的请求数。"""

    model_config = ConfigDict(extra="forbid")

    endpoint_id: int
    endpoint_name: str
    requests: int = Field(..., ge=0)


class LandingSummary(BaseModel):
    """实际落点分布：按请求号回查网关调用日志得到，报告不伪装成单一部署的测量。"""

    model_config = ConfigDict(extra="forbid")

    by_endpoint: list[EndpointLanding] = Field(default_factory=list, description="各端点接住的请求数")
    failover_requests: int = Field(0, ge=0, description="经过故障切换的请求数（retry_count > 0）")
    unmatched_requests: int = Field(0, ge=0, description="调用日志里没查到的成功请求数")


class FailureBucket(BaseModel):
    """一类失败的计数与其最近一条错误摘要，便于把失败归因到网关超时、熔断或上游报错。"""

    model_config = ConfigDict(extra="forbid")

    error_kind: str
    http_status: int | None = None
    count: int = Field(..., ge=1)
    last_detail: str | None = Field(None, description="该类失败最近一条的错误摘要（截断）")


class BenchmarkSummary(BaseModel):
    """``benchmark_run.summary``：全程汇总。运行期随落库周期刷新，终态定稿。"""

    model_config = ConfigDict(extra="forbid")

    requests: int = Field(0, ge=0, description="已结束且非取消的请求数（succeeded + failed）")
    succeeded: int = Field(0, ge=0)
    failed: int = Field(0, ge=0)
    cancelled: int = Field(0, ge=0)
    inflight: int = Field(0, ge=0, description="仍在途的请求数（终态恒为 0）")
    success_rate: float | None = Field(None, description="成功率 = succeeded / (succeeded + failed)")
    input_tokens: int | None = Field(None, description="成功请求的输入 token 合计（有 usage 的部分）")
    output_tokens: int | None = Field(None, description="成功请求的输出 token 合计（有 usage 的部分）")
    cached_tokens: int | None = Field(None, description="成功请求的缓存命中 token 合计（上游上报的部分）")
    input_tokens_known: int = Field(0, ge=0, description="输入 usage 已知的成功请求数")
    output_tokens_known: int = Field(0, ge=0, description="输出 usage 已知的成功请求数")
    cached_tokens_known: int = Field(0, ge=0, description="缓存命中数已知的成功请求数")
    usage_estimated: int = Field(0, ge=0, description="用量为估算值的成功请求数")
    avg_input_tokens: float | None = None
    avg_output_tokens: float | None = None
    cached_token_rate: float | None = Field(None, description="缓存命中率 = cached_tokens / input_tokens（0..1）")
    live_ttft_ms: Percentiles | None = Field(None, description="全程已收到首个内容的请求的首 Token 延迟")
    live_output_tokens: int | None = Field(None, ge=0, description="全程已收到的输出 token 估算量")
    elapsed_seconds: float = Field(0.0, ge=0, description="实际测试时长（秒，含尾部排空）")
    ttft_ms: Percentiles = Field(default_factory=Percentiles, description="首 Token 延迟四分位（毫秒）")
    avg_generation_speed: float | None = Field(None, description="平均生成速度（tok/s，按请求算术平均）")
    output_throughput: float | None = Field(None, description="全程输出吞吐（tok/s = 输出 token 合计 / 实际时长）")
    mean_total_ms: float | None = Field(None, description="平均完整响应耗时（毫秒）")
    active_conversations_peak: int = Field(0, ge=0, description="全程同时活跃会话数峰值")
    failures: list[FailureBucket] = Field(default_factory=list, description="失败按类别计数（按数量降序）")
    landing: LandingSummary = Field(default_factory=LandingSummary)
    progress: int = Field(0, ge=0, le=100, description="进度 0–100（后端计算，运行期封顶 99，终态才到 100）")
    client_limited: bool = Field(False, description="发压端事件循环是否出现过饱和（数据可能受客户端限制）")


class ExecutorInfo(BaseModel):
    """``benchmark_run.executor_info``：执行器所在控制平面的标识与事件循环延迟摘要。"""

    model_config = ConfigDict(extra="forbid")

    hostname: str
    pid: int
    version: str = Field(..., description="控制平面版本")
    pool_size: int = Field(..., ge=1, description="发压客户端连接池上限")
    loop_lag_max_ms: float = Field(0.0, ge=0, description="执行期间事件循环延迟的最大值（毫秒）")
    loop_lag_p99_ms: float | None = Field(None, description="最近一段事件循环延迟的 P99（毫秒）")


class MetricDefinition(BaseModel):
    """一条统计口径说明（随报告返回，页面与 PDF 的口径文字出处）。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    definition: str


# 统计口径说明：与 stats.py 的实现一一对应，改口径时同步改这里并递增 STATISTICS_VERSION。
STATISTIC_DEFINITIONS: tuple[MetricDefinition, ...] = (
    MetricDefinition(
        name="首 Token 延迟 TTFT",
        definition="从派发请求到首次收到有效内容（文本 / reasoning / 工具参数增量）的时间；"
        "响应头、role、心跳、空 delta、[DONE] 不算内容。非流式请求无此值。",
    ),
    MetricDefinition(
        name="TTFT 百分位",
        definition="对全程有效成功样本排序取 nearest-rank：第 ceil(N × p / 100) 个。"
        "按全部样本计算，不平均各时段的百分位。",
    ),
    MetricDefinition(
        name="平均生成速度",
        definition="每个请求 (输出 token − 1) / (末内容时刻 − 首内容时刻)，再对有效请求算术平均；"
        "输出不足 2 个 token 或无有效时间差的请求不参与。",
    ),
    MetricDefinition(
        name="输出吞吐量",
        definition="成功的流式请求按首内容至结束的时长分摊输出 token，非流式请求全部计入结束窗。"
        "窗口吞吐为该窗输出量除以该窗实际秒数，全程吞吐为成功请求输出总量除以实际时长。"
        "报告中的请求数、延迟和成功率按结束时刻归窗。",
    ),
    MetricDefinition(
        name="实时输出量",
        definition="实时层的到达估算：流式内容增量到达执行器即按裸文本口径（ASCII 约 4 字符 1 token）"
        "折算入账到到达时刻所在窗，窗口关闭即定稿、不回填。最终失败或被取消的请求在结束前已"
        "收到的部分照常计入（引擎确实吐出了这些 token）；因此实时层与终态报告的摊分实测值"
        "可能不同，实时页看它、报告页看摊分口径。",
    ),
    MetricDefinition(
        name="实时首 Token 延迟",
        definition="流式请求首次收到有效内容时即统计派发至该时刻的延迟，每个请求只计入首内容到达窗一次。"
        "全程按所有已收到首内容的请求计算百分位，包含在途及最终失败、取消的请求。",
    ),
    MetricDefinition(
        name="实时平均生成速度",
        definition="流式请求每次内容到达按（累计估算输出 token − 1）/ 首内容至当前内容的秒数更新。"
        "每窗对有内容到达且可测速的各请求取最后一次估算值再求平均，含在途及最终失败、取消的请求。"
        "不足 2 个估算 token 或无时间差时不计。",
    ),
    MetricDefinition(
        name="输入 token 归窗",
        definition="成功请求的输入 / 缓存 token 记在派发时刻所在窗（引擎 prefill 时消费），不随完成时刻押后。",
    ),
    MetricDefinition(
        name="对话并发数",
        definition="时间窗内同时活跃会话数的峰值。固定并发与阶梯压力中一次请求即一段会话；"
        "Coding Agent 从会话启动到结束持续活跃，含工具往返时间。",
    ),
    MetricDefinition(
        name="完整响应耗时",
        definition="从派发到响应完整结束的时间；平均值按有效成功请求数计算。",
    ),
    MetricDefinition(
        name="token 用量",
        definition="累加成功请求的 usage，多轮重复发送的历史每次都计入。上游未上报 usage 时按内容估算，"
        "缺少估算依据时记为未知。",
    ),
    MetricDefinition(
        name="成功率",
        definition="成功请求数 / (成功请求数 + 失败请求数)。用户主动取消的请求单独计数，不入分母；超时计为失败。",
    ),
)


def connection_pool_size(target_concurrency: int) -> int:
    """发压客户端的连接池上限：2 × 目标并发 + 8（在途请求占一半，余量给新建连接与排空）。

    创建 run 时由 ``BenchmarkConfig.from_request`` 写进冻结配置的 ``timeouts.pool_size``，
    领取时也按它给执行器信息——两处必须是同一个数，所以规则只在这里定义。
    """
    return 2 * target_concurrency + 8


def changed_rows(result) -> int:
    """条件更新实际改到的行数。结果对象没带 rowcount 或取到 None 时按 0 算。

    run 上的每一次状态迁移都是条件更新，发起方（执行器、看门狗、停止接口）都靠「是否
    恰好改到 1 行」判断迁移有没有成功。三处必须用同一个口径，所以只在这里定义。
    """
    return int(getattr(result, "rowcount", 0) or 0)


def nearest_rank(sorted_values: list[float], percentile: float) -> float | None:
    """nearest-rank 百分位：第 ``ceil(N × p / 100)`` 个（1 起）。空序列返回 None。

    入参必须已升序；调用方负责排序。
    """
    if not sorted_values:
        return None
    rank = math.ceil(len(sorted_values) * percentile / 100)
    rank = min(max(rank, 1), len(sorted_values))
    return sorted_values[rank - 1]


__all__ = [
    "STATISTICS_VERSION",
    "STATISTIC_DEFINITIONS",
    "changed_rows",
    "connection_pool_size",
    "RampConfig",
    "FixedConfig",
    "AgentToolsConfig",
    "AgentThinkingConfig",
    "AgentConfig",
    "BenchmarkMode",
    "CreateBenchmarkRunRequest",
    "ExecutorTimeouts",
    "LoadgenSpec",
    "BenchmarkConfig",
    "GatewayPolicySnapshot",
    "BenchmarkBindingSnapshot",
    "GpuModelCount",
    "LocalDeploymentCard",
    "BenchmarkModelSnapshot",
    "RequestSample",
    "Percentiles",
    "IntervalStats",
    "BenchmarkInterval",
    "EndpointLanding",
    "LandingSummary",
    "FailureBucket",
    "BenchmarkSummary",
    "ExecutorInfo",
    "MetricDefinition",
    "nearest_rank",
]
