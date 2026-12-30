"""基准测试服务层：模型目录聚合、创建（校验 + 快照冻结 + 幂等 + 互斥）、停止、删除、查询。

创建时的模型快照与目录端点共用同一份装配（:func:`assemble_model_snapshot`）——报告只读
快照，模型改名、下线、改绑定都不影响历史报告。

状态迁移用条件更新（按 id + 当前置状态才改，看影响行数）：执行器在另一个事务里随时可能写
同一行，「读出来改属性再 flush」发出的 UPDATE 只按 id 定位，会把刚写好的终态覆盖掉。
创建的互斥靠数据库的两道唯一约束兜底（幂等键、同一时刻至多一个未结束的测试）。
"""

from __future__ import annotations

import logging
import random

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from llmpod.apps.manager.benchmark.contract import (
    STATISTIC_DEFINITIONS,
    STATISTICS_VERSION,
    BenchmarkBindingSnapshot,
    BenchmarkConfig,
    BenchmarkInterval,
    BenchmarkModelSnapshot,
    CreateBenchmarkRunRequest,
    ExecutorTimeouts,
    GatewayPolicySnapshot,
    GpuModelCount,
    LoadgenSpec,
    LocalDeploymentCard,
    Percentiles,
    changed_rows,
)
from llmpod.apps.manager.benchmark.loadgen import LOADGEN_VERSION, TOKEN_ESTIMATE_NOTE
from llmpod.apps.manager.benchmark.session import MESSAGE_OVERHEAD_TOKENS
from llmpod.config.enums import ModelType
from llmpod.config.settings import settings
from llmpod.core.exceptions import Conflict, LLMPodValidationError, NotFound
from llmpod.apps.manager.deployment.models import (
    DeploymentGpuAssignment,
    ModelDeployment,
    ModelDeploymentInstance,
    ModelDeploymentReplica,
)
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.models import (
    Cluster,
    Model,
    ModelEndpoint,
    Node,
    Route,
    RouteBinding,
)

# 状态集合从 models.benchmark 单点引用：终态可删除；未结束（含排队）存在即不允许再创建
from llmpod.apps.manager.benchmark.models import TERMINAL_STATUSES, UNFINISHED_STATUSES, BenchmarkRun
from llmpod.utils import now_utc

log = logging.getLogger("llmpod.services.benchmark")

# 目录查询与创建校验共用的类别门槛（唯一定义处，两处都判它，避免口径漂移）。
# 基准测试只打 openai 协议的 /v1/chat/completions，因此放行有这个端点的生成类模型：
# 文本模型（llm）和多模态模型（multimodal）。embedding / rerank / image / stt / tts
# 没有 chat/completions 端点，打不到，故不进目录。
# 多模态模型进来的负载仍是纯文本消息（见 loadgen.messages），测的是它的文本对话路径，
# 不涉及图像输入与视觉编码器。
_MODEL_TYPES = (ModelType.LLM.value, ModelType.MULTIMODAL.value)

# 唯一约束名 → 冲突原因（并发创建撞约束时据此给出明确文案）
_CONSTRAINT_IDEMPOTENCY = "uq_benchmark_run_idempotency_key"
_CONSTRAINT_SINGLE_ACTIVE = "uq_benchmark_run_single_active"


# ---------------------------------------------------------------------------
# 模型目录：纯装配（不碰数据库，输入是已取出的行）
# ---------------------------------------------------------------------------
def executable_context_of(
    route_context: int | None, bindings: list[BenchmarkBindingSnapshot]
) -> tuple[int | None, str]:
    """可信上下文上限及其来源。

    上限 = 发布配置的上下文长度、各可打端点上下文中的最小有值者。可打端点的上下文
    取「端点登记值」或「本地部署运行时上下文」中有的那个——本地端点的登记值没人写，
    运行时上下文（引擎按它启动）才是可信的。全部缺失返回 (None, "未登记")。
    """
    limits: list[int] = []
    sources: set[str] = set()
    if route_context:
        limits.append(route_context)
        sources.add("发布配置")
    for binding in bindings:
        if not binding.benchmarkable:
            continue
        limit = binding.context_window or binding.runtime_context
        if limit:
            limits.append(limit)
            sources.add("端点登记" if binding.context_window else "部署运行时配置")
    if not limits:
        return None, "未登记"
    if len(sources) == 1:
        return min(limits), next(iter(sources))
    return min(limits), "与".join(sorted(sources))


def _source_of(bindings: list[BenchmarkBindingSnapshot]) -> str:
    kinds = {binding.upstream_type for binding in bindings}
    if kinds == {"local"}:
        return "local"
    if kinds == {"external"}:
        return "external"
    return "mixed"


def _deployment_card(
    deployment: ModelDeployment,
    *,
    replicas: list[ModelDeploymentReplica],
    engines: list[ModelDeploymentInstance],
    gpus: list[Gpu],
    assignments: list[DeploymentGpuAssignment],
    nodes: dict[str, Node],
    cluster_name: str | None,
    model: Model | None,
    endpoint_ids: list[int],
) -> LocalDeploymentCard:
    """装配一张本地部署卡。数字都是**部署级**汇总——GPU 分配按部署记，不是按副本。"""
    spec = deployment.spec or {}
    topology = spec.get("topology") or {}
    by_name: dict[str, int] = {}
    vram: set[float] = set()
    for gpu in gpus:
        by_name[gpu.name] = by_name.get(gpu.name, 0) + 1
        vram.add(gpu.total_vram_gb)
    first_engine = engines[0] if engines else None
    # 节点名：GPU 所在的节点，按节点 id 去重（同一节点的多张卡只算一个节点）
    hostnames: list[str] = []
    for node_id in sorted({gpu.node_id for gpu in gpus}):
        node = nodes.get(node_id)
        if node is not None and node.hostname not in hostnames:
            hostnames.append(node.hostname)
    return LocalDeploymentCard(
        deployment_id=deployment.deployment_id,
        name=deployment.name,
        status=deployment.status,
        engine=deployment.engine,
        cluster_id=deployment.cluster_id,
        cluster_name=cluster_name,
        ready_replicas=sum(1 for replica in replicas if replica.status == "serving"),
        total_replicas=len(replicas),
        tp=first_engine.tp if first_engine else None,
        pp=first_engine.pp if first_engine else None,
        ep=first_engine.ep if first_engine else None,
        max_model_len=topology.get("max_model_len"),
        image=spec.get("image"),
        image_tag=spec.get("image_tag"),
        gpu_models=[GpuModelCount(name=name, count=count) for name, count in sorted(by_name.items())],
        vram_per_gpu_gb=sorted(vram),
        # 没有任何分配记录才是「未提供」；有记录就如实求和，哪怕合计是 0
        allocated_vram_gb=(
            sum(assignment.allocated_vram_gb or 0 for assignment in assignments) if assignments else None
        ),
        node_hostnames=sorted(hostnames),
        endpoint_ids=sorted(endpoint_ids),
        quantization=model.quantization if model else None,
        weight_format=model.format if model else None,
        size_gb=model.size_gb if model else None,
        native_context=model.max_context if model else None,
    )


def assemble_model_snapshot(
    route: Route,
    bindings: list[RouteBinding],
    endpoints: dict[int, ModelEndpoint],
    deployments: dict[str, ModelDeployment],
    replicas_by_deployment: dict[str, list[ModelDeploymentReplica]],
    engines_by_deployment: dict[str, list[ModelDeploymentInstance]],
    assignments_by_deployment: dict[str, list[DeploymentGpuAssignment]],
    gpus_by_uuid: dict[str, Gpu],
    nodes_by_id: dict[str, Node],
    cluster_names: dict[int, str],
    models_by_id: dict[int, Model],
) -> BenchmarkModelSnapshot:
    """由已取出的各表行装配一份模型快照。目录端点与创建时共用。不含任何密钥。"""
    binding_snapshots: list[BenchmarkBindingSnapshot] = []
    endpoint_ids_by_deployment: dict[str, list[int]] = {}
    for binding in bindings:
        endpoint = endpoints.get(binding.endpoint_id)
        if endpoint is None:
            continue
        runtime_context = None
        if endpoint.deployment_id and endpoint.deployment_id in deployments:
            deployment = deployments[endpoint.deployment_id]
            runtime_context = ((deployment.spec or {}).get("topology") or {}).get("max_model_len")
        benchmarkable = binding.enabled and endpoint.enabled and endpoint.protocol == "openai"
        binding_snapshots.append(
            BenchmarkBindingSnapshot(
                endpoint_id=endpoint.id,
                name=endpoint.name,
                protocol=endpoint.protocol,
                upstream_type=endpoint.upstream_type,
                binding_enabled=binding.enabled,
                endpoint_enabled=endpoint.enabled,
                benchmarkable=benchmarkable,
                weight=binding.weight,
                priority=binding.priority,
                health_status=endpoint.health_status,
                engine_type=endpoint.engine_type,
                served_model=endpoint.served_model,
                context_window=endpoint.context_window,
                runtime_context=runtime_context,
                provider_name=endpoint.provider_name,
                capabilities=list(endpoint.capabilities or []),
                deployment_id=endpoint.deployment_id,
            )
        )
        if endpoint.deployment_id:
            endpoint_ids_by_deployment.setdefault(endpoint.deployment_id, []).append(endpoint.id)

    # 只装配本路由的端点挂着的部署。``deployments`` 是整批路由共用的字典（目录接口一次
    # 装配全部已发布模型），照着它遍历会把别的模型的部署卡——GPU 型号、显存、主机名——
    # 带进本模型的快照；``endpoint_ids_by_deployment`` 是按本路由的绑定建起来的，以它为准
    cards: list[LocalDeploymentCard] = []
    for deployment_id, endpoint_ids in endpoint_ids_by_deployment.items():
        deployment = deployments.get(deployment_id)
        if deployment is None:
            continue
        gpus = [
            gpus_by_uuid[assignment.gpu_uuid]
            for assignment in assignments_by_deployment.get(deployment_id, [])
            if assignment.gpu_uuid in gpus_by_uuid
        ]
        node_ids = {gpu.node_id for gpu in gpus}
        card = _deployment_card(
            deployment,
            replicas=replicas_by_deployment.get(deployment_id, []),
            engines=engines_by_deployment.get(deployment_id, []),
            gpus=gpus,
            assignments=assignments_by_deployment.get(deployment_id, []),
            nodes={node_id: nodes_by_id[node_id] for node_id in node_ids if node_id in nodes_by_id},
            cluster_name=cluster_names.get(deployment.cluster_id) if deployment.cluster_id is not None else None,
            model=models_by_id.get(deployment.model_id),
            endpoint_ids=endpoint_ids,
        )
        cards.append(card)

    executable_context, context_source = executable_context_of(route.context_length, binding_snapshots)
    return BenchmarkModelSnapshot(
        route_id=route.id,
        name=route.name,
        model_type=route.model_type,
        description=route.description,
        tags=list(route.tags or []),
        source=_source_of(binding_snapshots),
        context_length=route.context_length,
        failover_enabled=route.failover_enabled,
        failover_max_retries=route.failover_max_retries,
        bindings=binding_snapshots,
        deployments=cards,
        executable_context=executable_context,
        context_source=context_source,
        gateway=gateway_policy(),
    )


def gateway_policy() -> GatewayPolicySnapshot:
    """当前网关对上游的超时与熔断配置。高并发下的失败往往由它们决定，报告据此归因。"""
    return GatewayPolicySnapshot(
        upstream_ttfb_timeout_seconds=settings.upstream_ttfb_timeout,
        upstream_nonstream_timeout_seconds=settings.upstream_nonstream_timeout,
        upstream_failure_threshold=settings.upstream_failure_threshold,
        upstream_cooldown_seconds=settings.upstream_cooldown_seconds,
        affinity_enabled=settings.affinity_enabled,
    )


# ---------------------------------------------------------------------------
# 模型目录：取数（每张表一条 in_ 批量查，Python 侧分组）
# ---------------------------------------------------------------------------
async def snapshots_for_routes(db, routes: list[Route]) -> dict[int, BenchmarkModelSnapshot]:
    """给一批路由各装配一份快照：{route_id → 快照}。目录端点与创建时共用。

    分表批量查而不是 JOIN：一条路由可能挂多个端点、一个部署可能有多个副本，JOIN 会
    把行数乘起来再在 Python 里去重；分表查每张表只取需要的行，分组逻辑也一目了然。
    """
    if not routes:
        return {}
    route_ids = [route.id for route in routes]
    bindings = list((await db.execute(select(RouteBinding).where(RouteBinding.route_id.in_(route_ids)))).scalars())
    endpoint_ids = {binding.endpoint_id for binding in bindings}
    endpoints: dict[int, ModelEndpoint] = {}
    if endpoint_ids:
        rows = await db.execute(select(ModelEndpoint).where(ModelEndpoint.id.in_(endpoint_ids)))
        endpoints = {row.id: row for row in rows.scalars()}

    deployment_ids = {e.deployment_id for e in endpoints.values() if e.deployment_id}
    deployments: dict[str, ModelDeployment] = {}
    replicas_by_deployment: dict[str, list[ModelDeploymentReplica]] = {}
    engines_by_deployment: dict[str, list[ModelDeploymentInstance]] = {}
    assignments_by_deployment: dict[str, list[DeploymentGpuAssignment]] = {}
    gpus_by_uuid: dict[str, Gpu] = {}
    nodes_by_id: dict[str, Node] = {}
    cluster_names: dict[int, str] = {}
    models_by_id: dict[int, Model] = {}
    if deployment_ids:
        rows = await db.execute(select(ModelDeployment).where(ModelDeployment.deployment_id.in_(deployment_ids)))
        deployments = {row.deployment_id: row for row in rows.scalars()}

        rows = await db.execute(
            select(ModelDeploymentReplica).where(ModelDeploymentReplica.deployment_id.in_(deployment_ids))
        )
        for replica in rows.scalars():
            replicas_by_deployment.setdefault(replica.deployment_id, []).append(replica)
        replica_ids = [replica.replica_id for replicas in replicas_by_deployment.values() for replica in replicas]
        if replica_ids:
            rows = await db.execute(
                select(ModelDeploymentInstance).where(ModelDeploymentInstance.replica_id.in_(replica_ids))
            )
            engines_by_replica = {engine.replica_id: engine for engine in rows.scalars()}
            for deployment_id, replicas in replicas_by_deployment.items():
                engines_by_deployment[deployment_id] = [
                    engines_by_replica[replica.replica_id]
                    for replica in replicas
                    if replica.replica_id in engines_by_replica
                ]

        rows = await db.execute(
            select(DeploymentGpuAssignment).where(DeploymentGpuAssignment.deployment_id.in_(deployment_ids))
        )
        for assignment in rows.scalars():
            assignments_by_deployment.setdefault(assignment.deployment_id, []).append(assignment)
        gpu_uuids = {
            assignment.gpu_uuid for assignments in assignments_by_deployment.values() for assignment in assignments
        }
        if gpu_uuids:
            rows = await db.execute(select(Gpu).where(Gpu.uuid.in_(gpu_uuids)))
            gpus_by_uuid = {gpu.uuid: gpu for gpu in rows.scalars()}
            node_ids = {gpu.node_id for gpu in gpus_by_uuid.values()}
            rows = await db.execute(select(Node).where(Node.id.in_(node_ids)))
            nodes_by_id = {node.id: node for node in rows.scalars()}

        cluster_ids = {d.cluster_id for d in deployments.values()}
        rows = await db.execute(select(Cluster).where(Cluster.id.in_(cluster_ids)))
        cluster_names = {cluster.id: cluster.name for cluster in rows.scalars()}
        model_ids = {d.model_id for d in deployments.values()}
        rows = await db.execute(select(Model).where(Model.id.in_(model_ids)))
        models_by_id = {model.id: model for model in rows.scalars()}

    out: dict[int, BenchmarkModelSnapshot] = {}
    for route in routes:
        out[route.id] = assemble_model_snapshot(
            route,
            [binding for binding in bindings if binding.route_id == route.id],
            endpoints,
            deployments,
            replicas_by_deployment,
            engines_by_deployment,
            assignments_by_deployment,
            gpus_by_uuid,
            nodes_by_id,
            cluster_names,
            models_by_id,
        )
    return out


async def list_benchmark_models(db) -> list[BenchmarkModelSnapshot]:
    """模型目录：全部已发布的文本 / 多模态模型及其快照，按模型名排序。

    目录端点直接返回快照——「能不能压」看快照里有没有可打端点，前端据此置灰。
    """
    routes = list(
        (
            await db.execute(
                select(Route)
                .where(Route.status == "published", Route.model_type.in_(_MODEL_TYPES))
                .order_by(Route.name)
            )
        ).scalars()
    )
    snapshots = await snapshots_for_routes(db, routes)
    return [snapshots[route.id] for route in routes if route.id in snapshots]


# ---------------------------------------------------------------------------
# 创建
# ---------------------------------------------------------------------------
def _constraint_name_of(exc: IntegrityError) -> str | None:
    """从 IntegrityError 里取出被违反的约束名（asyncpg 的异常带 constraint_name）。"""
    cause = getattr(getattr(exc, "orig", None), "__cause__", None)
    return getattr(cause, "constraint_name", None)


# 上下文校验给聊天模板留的余量（token）。引擎校验的是「实际 prompt + 输出上限 ≤ 上限」，
# 实际 prompt = 消息文本 + 聊天模板的固定开销（角色标记、消息分隔符、生成提示，有的还带
# 默认系统提示）。这部分开销是常数、各模型不同：在真机上用 Qwen 0.5B 的自带模板实测约 30
# （输入 16 token 时引擎分出 45），带系统提示或工具定义占位的模板更长。48 给这些留出
# 余量，对常见上限（8K 起）可以忽略，又能拦住「恰好贴着上限」的配置——那类配置会被模板
# 开销顶过线，引擎对每个请求都回 400。
CHAT_TEMPLATE_RESERVE_TOKENS = 48


def _agent_tool_round_tokens(config: BenchmarkConfig) -> int:
    """Coding Agent 第一轮内因工具往返累积进会话历史的 token 数；非 agent 或工具关闭为 0。

    每次工具往返 = 模型写一次工具调用参数（输出）+ 工具返回的一段内容（进历史）。调用参数
    按「输出全用在参数上」的保守口径算，工具返回按配置的目标 token 数算，每条消息再加
    会话执行器记账用的结构开销。
    """
    agent = config.agent
    if agent is None or not agent.tools.enabled:
        return 0
    per_round_trip = config.max_output_tokens + agent.tools.result_tokens
    return agent.tools.round_trips * (per_round_trip + MESSAGE_OVERHEAD_TOKENS)


def _validate_context(config: BenchmarkConfig, snapshot: BenchmarkModelSnapshot) -> None:
    """请求体积不得超过模型的可信上下文上限；上限未登记时不校验数值。

    单请求口径：输入 + 聊天模板余量 + 输出上限。agent 模式还要把第一轮内工具往返累积进
    历史的体积算进去：只校验单请求的话，「输入 1000 + 工具返回 1000」这种配置能建出来，
    但在 2048 上下文的模型上每个会话都会死在第一次工具往返之后，整个 run 跑不成。
    """
    limit = snapshot.executable_context
    if limit is None:
        return
    tool_round = _agent_tool_round_tokens(config)
    needed = config.input_tokens + config.max_output_tokens + tool_round
    if needed + CHAT_TEMPLATE_RESERVE_TOKENS > limit:
        parts = f"输入 {config.input_tokens} + 输出上限 {config.max_output_tokens}"
        if tool_round:
            parts += f" + 第一轮工具往返约 {tool_round}"
        raise LLMPodValidationError(
            f"{parts} 共 {needed} token，"
            f"加上聊天模板约 {CHAT_TEMPLATE_RESERVE_TOKENS} token 的开销后超过该模型的上下文上限 "
            f"{limit}（依据：{snapshot.context_source}）"
        )


async def _assert_no_active_run(db) -> None:
    """已有未结束的测试则拒绝创建。数据库的部分唯一索引兜住并发下的漏网。"""
    active = (
        await db.execute(select(BenchmarkRun.id).where(BenchmarkRun.status.in_(UNFINISHED_STATUSES)).limit(1))
    ).scalar_one_or_none()
    if active is not None:
        raise Conflict("已有基准测试正在运行，同一时刻只能运行一个，请等它结束或先停止它")


async def _create_now(
    db,
    *,
    config: BenchmarkConfig,
    snapshot: BenchmarkModelSnapshot,
    created_by_user_id: int | None,
    created_by_username: str,
    idempotency_key: str | None,
) -> BenchmarkRun:
    run = BenchmarkRun(
        created_by_user_id=created_by_user_id,
        created_by_username=created_by_username,
        mode=config.mode,
        status=BenchmarkRun.STATUS_QUEUED,
        config=config.model_dump(),
        model_snapshot=snapshot.model_dump(),
        statistics_version=STATISTICS_VERSION,
        # 显式给空数组：列上的 default=list 只在 INSERT 时作为参数生效，不回填到对象上。
        # 创建接口 flush 后直接序列化返回，不显式给的话 timeline 在 Python 侧是 None → 500
        timeline=[],
        planned_requests=config.planned_requests,
        planned_duration_seconds=config.planned_duration_seconds,
        idempotency_key=idempotency_key,
    )
    db.add(run)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        constraint = _constraint_name_of(exc)
        if constraint == _CONSTRAINT_SINGLE_ACTIVE:
            raise Conflict("已有基准测试正在运行，同一时刻只能运行一个，请等它结束或先停止它") from exc
        if constraint == _CONSTRAINT_IDEMPOTENCY:
            # 不是「键用错了」，是同一个键的另一个请求抢先提交了：交给调用方按键回查，
            # 按幂等命中返回已有的那条记录。在这里报「请换一个键」会让用户换键重发，
            # 而那恰好再压一轮——正是幂等键要防的事
            raise _IdempotencyRace() from exc
        raise
    return run


class _IdempotencyRace(Exception):
    """两个带同一个幂等键的请求几乎同时到达，另一个抢先提交了。"""


async def create_benchmark_run(
    db,
    *,
    body: CreateBenchmarkRunRequest,
    created_by_user_id: int | None,
    created_by_username: str,
    idempotency_key: str | None = None,
) -> tuple[BenchmarkRun, bool]:
    """创建一次基准测试。返回 (run, 是否新建)。

    幂等：带同一个 Idempotency-Key 的重复请求返回已有 run（不重复发压），此时第二个
    返回值为 False。两个同键请求几乎同时到达（双击、传输层重试）时，后提交的那个撞
    幂等键唯一约束，同样按幂等命中返回对方刚建的那条。
    """
    if not settings.benchmark_enabled:
        raise LLMPodValidationError("基准测试功能未开启（LLMPOD_BENCHMARK_ENABLED=false）")
    if idempotency_key:
        existing = (
            await db.execute(select(BenchmarkRun).where(BenchmarkRun.idempotency_key == idempotency_key))
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

    route = (await db.execute(select(Route).where(Route.id == body.model_id))).scalar_one_or_none()
    if route is None:
        # model_id 是请求体里的字段而非 URL 资源，与下面两条同属创建校验，用同一种错误：
        # 前端按 error_code 处理这组校验时不必为「模型不存在」单列一种
        raise LLMPodValidationError(f"用于基准测试的模型不存在: id={body.model_id}")
    if route.status != "published":
        raise LLMPodValidationError(f"模型「{route.name}」未发布，无法对其做基准测试")
    if route.model_type not in _MODEL_TYPES:
        raise LLMPodValidationError(
            f"模型「{route.name}」的类别是 {route.model_type}，基准测试只支持文本模型和多模态模型"
        )

    snapshot = (await snapshots_for_routes(db, [route]))[route.id]
    if not any(binding.benchmarkable for binding in snapshot.bindings):
        raise LLMPodValidationError(
            f"模型「{route.name}」没有可用的 openai 协议端点，无法做基准测试"
            "（绑定未启用、端点已停用或端点不是 openai 协议）"
        )

    config = BenchmarkConfig.from_request(
        body,
        # pool_size 这里只是占位：目标并发要到分支补齐后才确定，from_request 会按
        # 2 × 目标并发 + 8 重新算并覆盖它
        timeouts=ExecutorTimeouts(
            connect_seconds=settings.benchmark_client_connect_timeout_seconds,
            read_seconds=settings.benchmark_client_read_timeout_seconds,
            request_seconds=settings.benchmark_client_request_timeout_seconds,
            pool_size=1,
        ),
        loadgen=LoadgenSpec(
            generator_version=LOADGEN_VERSION,
            seed=random.randrange(2**32),
            token_estimate=TOKEN_ESTIMATE_NOTE,
        ),
    )
    _validate_context(config, snapshot)
    await _assert_no_active_run(db)
    try:
        run = await _create_now(
            db,
            config=config,
            snapshot=snapshot,
            created_by_user_id=created_by_user_id,
            created_by_username=created_by_username,
            idempotency_key=idempotency_key,
        )
    except _IdempotencyRace:
        # 另一个同键请求刚提交：回查它建的那条，按幂等命中返回（不重复发压）
        existing = (
            await db.execute(select(BenchmarkRun).where(BenchmarkRun.idempotency_key == idempotency_key))
        ).scalar_one_or_none()
        if existing is None:
            # 理论上不会到这里：唯一约束生效说明那一行确实存在。查不到就如实报冲突
            raise Conflict("幂等键重复，请稍后重试") from None
        return existing, False
    return run, True


# ---------------------------------------------------------------------------
# 停止 / 删除
# ---------------------------------------------------------------------------
async def get_benchmark_run(db, run_id: int) -> BenchmarkRun:
    run = await db.get(BenchmarkRun, run_id)
    if run is None:
        raise NotFound(f"基准测试记录不存在: id={run_id}")
    return run


async def stop_benchmark_run(db, run_id: int) -> tuple[BenchmarkRun, bool]:
    """请求停止。返回 (run, 是否由本次调用改了状态)。

    幂等：queued 的直接 stopped（还没发任何请求）；running 的置 stopping，等执行器取消
    在途并定稿；已是 stopping 或终态的原样返回，不报错。重复停止时第二个返回值为
    False，路由层据此不再通知执行器。

    两次状态迁移都是条件更新（按 id + 读到的那个状态才改）。不能「读出来改属性再
    flush」：那样发出的是只按 id 定位的 UPDATE，而执行器在另一个事务里随时可能写这一
    行——它刚定稿成 completed，这里会把终态覆盖回 stopping，之后没人再推进这一行，
    要等看门狗按心跳超时把一次正常完成的测试误标成「执行器卡死」。条件更新没改到行
    说明状态在读与写之间变过，按最新状态接着判断。
    """
    run = await get_benchmark_run(db, run_id)
    if run.status == BenchmarkRun.STATUS_QUEUED:
        result = await db.execute(
            update(BenchmarkRun)
            .where(BenchmarkRun.id == run_id, BenchmarkRun.status == BenchmarkRun.STATUS_QUEUED)
            .values(status=BenchmarkRun.STATUS_STOPPED, finished_at=now_utc())
        )
        if changed_rows(result) == 1:
            await db.refresh(run)
            return run, True
        # 没改到：恰在此间被执行器领走。用户确实点了停止，按最新状态接着判断
        await db.refresh(run)
    if run.status == BenchmarkRun.STATUS_RUNNING:
        result = await db.execute(
            update(BenchmarkRun)
            .where(BenchmarkRun.id == run_id, BenchmarkRun.status == BenchmarkRun.STATUS_RUNNING)
            .values(status=BenchmarkRun.STATUS_STOPPING)
        )
        changed = changed_rows(result) == 1
        await db.refresh(run)
        return run, changed
    return run, False


async def delete_benchmark_run(db, run_id: int) -> None:
    """删除一条**终态**记录。未结束的先停止再删——避免与执行器、看门狗抢着写状态。

    记录不存在时静默（删除幂等）。
    """
    run = await db.get(BenchmarkRun, run_id)
    if run is None:
        return
    if run.status not in TERMINAL_STATUSES:
        raise Conflict("基准测试还在进行中，请先停止再删除")
    await db.delete(run)


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
async def list_benchmark_runs(db, *, page: int, page_size: int) -> tuple[list[BenchmarkRun], int]:
    """记录列表（按 id 倒序）：(当页行, 总数)。

    timeline 列不取：列表行的响应模型（BenchmarkRunOut）不含窗口数组，一小时的 run 每行
    几十 KB JSONB，读了又丢纯属浪费。详情/报告另走 :func:`get_benchmark_run`，按主键取全列。
    """
    total = (await db.execute(select(func.count()).select_from(BenchmarkRun))).scalar() or 0
    rows = await db.execute(
        select(BenchmarkRun)
        .options(defer(BenchmarkRun.timeline))
        .order_by(BenchmarkRun.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(rows.scalars()), int(total or 0)


def _display_ttft(values: Percentiles) -> Percentiles:
    return Percentiles(
        p50=values.p50 or 0.0,
        p90=values.p90 or 0.0,
        p95=values.p95 or 0.0,
        p99=values.p99 or 0.0,
    )


def intervals_of(run: BenchmarkRun, *, after_sequence: int = -1) -> list[BenchmarkInterval]:
    """时间窗口数组里序号大于 ``after_sequence`` 的部分。

    前端要跟踪尾窗变化时，把 ``after_sequence`` 传「最后一个已关闭窗口的序号」：尾窗
    的序号大于它，每次都会被重新带回（带新的 revision），已关闭的窗口不会重传。

    流式折线缺少样本时仅在窗口响应中补 0，避免连续多个窗口无内容到达时断线。
    这些展示值不写回快照，也不参与全程汇总。
    """
    timeline = run.timeline or []
    stream = run.config.get("stream", True)
    out: list[BenchmarkInterval] = []
    for element in timeline:
        window = BenchmarkInterval.model_validate(element)
        if window.sequence <= after_sequence:
            continue
        if stream and window.end_ms > window.start_ms:
            stats = window.stats
            stats.ttft_ms = _display_ttft(stats.ttft_ms)
            stats.avg_generation_speed = stats.avg_generation_speed or 0.0
            stats.output_throughput = stats.output_throughput or 0.0
            # 旧快照没有采集实时延迟和速度，保留缺失状态。
            if run.statistics_version == "v3":
                stats.live_ttft_ms = _display_ttft(stats.live_ttft_ms or Percentiles())
                stats.live_avg_generation_speed = stats.live_avg_generation_speed or 0.0
        out.append(window)
    return out


def run_progress(run: BenchmarkRun) -> int:
    """run 的进度（0–100）：取汇总里的值，没有汇总就是 0。"""
    summary = run.summary or {}
    progress = summary.get("progress")
    return int(progress) if isinstance(progress, int) else 0


def build_report(run: BenchmarkRun) -> dict:
    """终态完整报告的素材：配置快照、模型快照、全程汇总、全部窗口、统计口径说明。

    返回字典而不是 ORM 对象——报告是「run 行 + 内嵌窗口 + 口径定义」的组合投影，由
    路由层按 Out 模型序列化。
    """
    failed = run.status == BenchmarkRun.STATUS_FAILED
    return {
        "run": run,
        "intervals": intervals_of(run),
        "definitions": STATISTIC_DEFINITIONS,
        # 失败的 run 丢了最后一次落库之后的增量（崩溃窗口内的样本只在内存里）
        "incomplete": failed,
        "incomplete_reason": run.error_message if failed else None,
    }
