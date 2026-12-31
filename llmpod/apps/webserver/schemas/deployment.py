"""部署、引擎实例与副本。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from llmpod.apps.manager.deployment.models import DeployLog, Instance, ModelDeployment
from llmpod.apps.manager.deployment.schemas import DeploymentConfig, InstanceSpec
from llmpod.apps.webserver.schemas.endpoints import ModelEndpointOut
from llmpod.apps.webserver.schemas.orm import orm_schema


class ModelDeploymentOut(
    orm_schema(ModelDeployment, exclude=["legacy_ascend"], jsonb_types={"spec": DeploymentConfig})
):
    stop_pending: bool = Field(False, description="已请求停止，实例退出或显卡释放尚未确认")


class _InstanceSpecOut(InstanceSpec):
    legacy_ascend: bool = Field(False, exclude=True)
    legacy_ascend_conflict: bool = Field(False, exclude=True)
    ascend_chip_uuids: list[str] | None = Field(None, exclude=True)


InstanceOut: type[BaseModel] = orm_schema(Instance, jsonb_types={"spec": _InstanceSpecOut})


DeployLogOut: type[BaseModel] = orm_schema(DeployLog)


class EngineInstanceOut(BaseModel):
    """引擎实例（一个推理引擎进程组；多机引擎展开为多个容器分片）。

    手写模型：字段投影自 ``model_deployment_instance`` 表（四层模型第三层），status 是
    投影链权威值（全部分片 READY + head 健康 ⇔ ready），前端不自行从容器状态推导。
    """

    instance_id: str = Field(..., description="引擎实例ID")
    role: str = Field(..., description="引擎角色：full | prefill | decode（prefill 永不出端点）")
    tp: int = Field(..., description="张量并行度")
    pp: int = Field(..., description="流水线并行度")
    ep: int = Field(..., description="专家并行度")
    nnodes: int = Field(..., description="跨机节点数")
    gpu_arch: str | None = Field(None, description="调度架构：nvidia | cann")
    status: str = Field(..., description="provisioning | starting | ready | down（投影）")
    shard_ids: list[str] = Field(
        default_factory=list, description="容器分片 instance_id 列表（instances 平铺行的关联键）"
    )


class DeploymentReplicaOut(BaseModel):
    """部署副本（模板的一份完整拷贝；隔离边界 / 故障域 / 伸缩单位）。

    手写模型：字段投影自 ``model_deployment_replica`` 表 + 引擎子层组装；status 是投影
    链权威值（份内全部引擎 ready ⇔ serving）。``endpoint_ids`` 给出该份的端点行反查
    （端点表一副本一协议一行），前端免自行 join。
    """

    replica_id: str = Field(..., description="副本ID")
    seq: int = Field(..., description="份内序号（0..copies-1；缩容 LIFO 从最大 seq 删）")
    status: str = Field(..., description="provisioning | serving | down（投影）")
    engines: list[EngineInstanceOut] = Field(default_factory=list, description="份内引擎实例")
    endpoint_ids: list[int] = Field(default_factory=list, description="该份端点行 ID（→ endpoints[].id）")


class DeploymentDetailOut(BaseModel):
    """部署详情组合输出（deployment + instances + endpoints + replicas 四层视图）。

    ``instances`` 保持平铺（每行带 model_deployment_instance_id + spec.replica_idx），
    副本/引擎层级在 ``replicas``——旧图渲染不受影响，新图按层级组装。
    """

    deployment: ModelDeploymentOut
    instances: list[InstanceOut]
    endpoints: list[ModelEndpointOut] = []
    replicas: list[DeploymentReplicaOut] = Field(
        default_factory=list, description="副本层（四层化前的旧数据为空列表，前端回退平铺分组）"
    )


class DeployNodeSummaryItem(BaseModel):
    """某部署每节点当前步骤/状态摘要（取该节点最后一条 deploy_log）。

    手写模型（latest_log_by_node 的聚合产出，非 ORM 直接映射）；updated_at 为 ISO8601 字符串。
    """

    node_id: str | None = Field(default=None, description="节点ID")
    node_hostname: str | None = Field(default=None, description="节点主机名")
    node_ip: str | None = Field(default=None, description="节点 IP")
    step: str | None = Field(default=None, description="当前步骤")
    status: str | None = Field(default=None, description="步骤进度状态")
    level: str | None = Field(default=None, description="日志级别")
    message: str | None = Field(default=None, description="最后一条消息")
    updated_at: str | None = Field(default=None, description="最后一条日志时间（ISO8601）")


class CreateDeploymentRequest(BaseModel):
    cluster_id: int = Field(..., description="集群ID")
    # 1~247：多副本端点名 = 部署名 +「·副本N」后缀（上限 8 字符），列宽 255 收得下
    name: str = Field(..., min_length=1, max_length=247, description="部署名称")
    model_id: int = Field(..., description="模型ID")
    engine: str = Field("vllm", description="引擎：vllm（v1 唯一）")
    spec: DeploymentConfig = Field(
        default_factory=DeploymentConfig, description="部署配置（topology/engine_params/health_check/...）"
    )
    force: bool = Field(
        False, description="强制部署：忽略预检/同子网等启发式约束（显存不足/跨子网仍尝试，由调度器/NCCL 最终裁决）"
    )


class DeploymentActionData(BaseModel):
    """部署 stop/start 后的目标态回执。"""

    stop_pending: bool = False

    deployment_id: str = Field(..., description="部署ID")
    status: str = Field(..., description="操作后的部署状态（stopped / creating）")


class DeploymentDeleteData(BaseModel):
    """部署删除回执（级联清实例/assignment/endpoint/日志）。"""

    deployment_id: str = Field(..., description="部署ID")
    deleted: bool = Field(True, description="删除是否生效")


class ScalePreviewData(BaseModel):
    """副本调整预览（只读；打开对话框即调）。"""

    current_copies: int = Field(..., description="当前份数")
    per_copy_gpus: int = Field(..., description="每份卡数（tp×pp×ep÷nnodes×nnodes）")
    max_feasible_copies: int = Field(..., description="可扩上限（按调度规则试算；等于当前份数表示不可扩）")
    free_gpus: int = Field(..., description="空闲卡数（当前 arch、未被本部署占用）")
    suggested_placement: dict | None = Field(
        None, description="再扩一份的调度预览（gpu_uuids/node_ids；不可扩为 None）"
    )


class ScaleRequest(BaseModel):
    """副本调整请求。"""

    copies: int = Field(..., ge=1, description="目标份数（缩容下限 1；缩到 0 = 停止部署，是另一操作）")


class ScaleActionData(BaseModel):
    """副本调整回执。"""

    deployment_id: str = Field(..., description="部署ID")
    copies: int = Field(..., description="目标份数")
    status: str = Field(..., description="部署状态（running；SCALING 为内部子态）")


class ContainerLogsItem(BaseModel):
    """单实例容器日志尾部（引擎崩溃诊断）。"""

    instance_id: str = Field(..., description="实例ID")
    node_id: str | None = Field(None, description="节点ID（未分配为 None）")
    container_name: str = Field(..., description="容器名（llmpod-{deployment短}-{instance}）")
    status: str = Field(..., description="实例状态（READY/CRASHED/...）")
    logs: str | None = Field(None, description="日志尾部（取不到为 None）")
    error: str | None = Field(None, description="拉取失败原因（成功为 None）")


class InstanceCommandOut(BaseModel):
    """实例实际下发的完整 docker run 命令（容器诊断）。"""

    found: bool = Field(..., description="是否取到启动命令（无 task 行/ payload 不可解析为 False）")
    command: str | None = Field(None, description="完整 docker run 命令（含续行符，可直接复制执行）")
    image: str | None = Field(None, description="容器镜像")
    container_name: str | None = Field(None, description="容器名")
    task_status: str | None = Field(None, description="下发任务状态（SUCCESS/FAILED/...）")
    attempt: int | None = Field(None, description="尝试序号")
    dispatched_at: str | None = Field(None, description="下发时间（ISO8601）")


class EditPreview(BaseModel):
    generated_command: str | None = None
    version: int
    max_model_len: int | None
    kv_cache_gb: float
    required_vram_gb: dict[str, float]
    reserved_vram_gb: dict[str, float]
    reserved_ram_gb: dict[str, float]
    warnings: list[str]
    advisories: list[str] = Field(default_factory=list, description="仅供提示的风险，无需强制提交")
