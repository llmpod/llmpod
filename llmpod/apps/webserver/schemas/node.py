"""节点、GPU 及其心跳上报的运行时状态。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from llmpod.apps.manager.nodes.decommission import NodeCleanupReport
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.node import Node

GpuOut: type[BaseModel] = orm_schema(Gpu)
NodeOut: type[BaseModel] = orm_schema(Node)


class NodeRuntimeOut(BaseModel):
    """节点实时资源使用摘要（CPU / 内存 / 磁盘 + GPU 聚合），供节点列表前端渲染。

    数据来自 Manager 进程内实时缓冲（心跳镜像），非 DB；离线节点为 ``None``。
    ``gpu_utilization`` 为该节点所有 GPU 核心利用率均值；``used_vram_gb`` /
    ``total_vram_gb`` 为逐卡显存求和。
    """

    cpu_percent: float = Field(0.0, description="CPU 使用率 0-100")
    memory_used_gb: float = Field(0.0, description="已用内存（GB）")
    memory_percent: float = Field(0.0, description="内存使用率 0-100")
    disk_total_gb: float = Field(0.0, description="根分区总量（GB）")
    disk_used_gb: float = Field(0.0, description="根分区已用（GB）")
    disk_percent: float = Field(0.0, description="根分区使用率 0-100")
    gpu_count: int = Field(0, description="GPU 数量")
    gpu_utilization: float = Field(0.0, description="GPU 核心利用率均值 0-100")
    used_vram_gb: float = Field(0.0, description="已用显存求和（GB）")
    total_vram_gb: float = Field(0.0, description="显存总量求和（GB）")


class NodeDetailOut(NodeOut):
    """节点 + 所属集群名称 + 实时资源使用摘要 + 版本比对。

    ``cluster_name`` 由 ``enrich_nodes``（node_service）装配；
    ``runtime`` 由 ``enrich_nodes_runtime``（node_service，读 Manager 实时缓冲）装配，
    离线节点为 ``None``；``version_status`` 由 ``enrich_nodes_version_status`` 装配
    （节点版本 vs manager 版本：ok | outdated | newer | unknown）。
    """

    cluster_name: str | None = Field(default=None, description="所属集群名称（关联 cluster 表装配，可空）")
    udocker_deployments: list[str] | None = Field(None, description="节点详情中的 udocker 关联部署，含已停止部署")
    control_online: bool | None = Field(default=None, description="节点控制 WebSocket 是否已连接")
    upgrade_message: str | None = Field(default=None, description="最近一次升级结果（当前连接由升级结果回传装配）")
    tunnel_error: str | None = Field(default=None, description="数据隧道地址配置或协议协商错误及处理建议")
    tunnel_observed_at: int | None = Field(default=None, description="网关最后观测数据隧道状态的 Unix 时间戳（秒）")
    tunnel_status: str | None = Field(default=None, description="数据隧道 online | offline | unknown，直连为空")
    runtime: NodeRuntimeOut | None = Field(default=None, description="实时资源使用摘要（在线节点装配，离线为 null）")
    version_status: str = Field(
        default="unknown", description="版本比对：ok=同版 | outdated=落后 | newer=超前 | unknown=未上报/不可解析"
    )


class GpuRuntimeOut(BaseModel):
    """GPU 实时指标摘要（显存 / 利用率 / 温度 / 功耗等），供 GPU 列表前端渲染。

    数据来自 Manager 进程内实时缓冲（心跳镜像），非 DB；缓冲无该卡数据（节点离线 /
    未上报）为 ``None``。全量监控字段走编排侧 ``GpuMetricOut``（/nodes/{id}/gpus）。
    与 ``NodeRuntimeOut`` 同属运行时投影族：非 ORM 衍生、手写定义，字段描述与
    wire ``GpuInfo``（tunnel/schemas/system.py）保持一致。
    """

    used_vram_gb: float = Field(..., description="已用显存（GB）")
    memory_utilization: float = Field(..., description="显存利用率 0-100")
    utilization: float = Field(..., description="GPU 核心利用率 0-100")
    temperature: int = Field(..., description="温度（℃）")
    fan_speed: int = Field(..., description="风扇转速百分比 0-100")
    power_draw_w: float = Field(..., description="当前功耗（W）")
    power_limit_w: float = Field(..., description="功耗上限（W）")
    sm_clock_mhz: int = Field(..., description="SM 时钟频率（MHz）")
    mem_clock_mhz: int = Field(..., description="显存时钟频率（MHz）")
    process_count: int = Field(..., description="GPU 上下文进程数")


class GpuDetailOut(GpuOut):
    """GPU + 所属节点主机名 / 集群信息（关联 node / cluster 表）+ 实时指标。

    ``node_hostname`` / ``cluster_id`` / ``cluster_name`` 由 ``enrich_gpus``（node_service）装配；
    ``runtime`` 由 ``enrich_gpus_runtime``（node_service，读 Manager 实时缓冲）装配，
    无数据（离线 / 未上报）为 ``null``。
    """

    node_hostname: str | None = Field(default=None, description="所属节点主机名（关联 node 表装配，可空）")
    cluster_id: int | None = Field(default=None, description="所属集群ID（经 node → cluster 装配，可空）")
    cluster_name: str | None = Field(default=None, description="所属集群名称（经 node → cluster 装配，可空）")
    runtime: GpuRuntimeOut | None = Field(
        default=None, description="实时指标摘要（读 Manager 实时缓冲，无数据为 null）"
    )


class UpdateNodeRequest(BaseModel):
    remark: str | None = Field(None, description="节点备注；不传则不修改")
    status: str | None = Field(
        None, description="节点状态：online | offline | maintenance | busy | drained；不传则不修改"
    )
    allowed_capabilities: list[str] | None = Field(
        None, description="允许该节点使用的能力标签全集（全量替换）；不传则不修改"
    )


class NodeDeleteData(BaseModel):
    """注销节点回执（级联删该节点 GPU 记录；在线时已通知自清理）。"""

    id: str = Field(..., description="被注销节点ID（Manager 分配的 UUID）")
    deleted: bool = Field(True, description="删除是否生效")
    notified: bool = Field(False, description="是否向在线节点下发过自清理通知（$node_decommission）")
    cleaned: bool = Field(False, description="udocker 已回执卸载成功或 Docker 节点已断开控制连接")
    cleanup: NodeCleanupReport | None = Field(None, description="勾选数据清理时节点返回的实际结果")
    deleted_deployments: list[str] = Field(
        default_factory=list, description="强制移除时连带删除的部署ID（正常注销恒为空列表）"
    )


class NodeUpgradeItem(BaseModel):
    """升级提议回执（单节点 / 批量逐节点共用形态）。"""

    id: str = Field(..., description="节点ID")
    dispatched: bool = Field(..., description="升级提议是否已下发（$node_upgrade）")
    reason: str | None = Field(None, description="未下发原因（如节点不在线、版本不落后、下发失败）")


class NodeUpgradeBatchRequest(BaseModel):
    node_ids: list[str] | None = Field(None, description="目标节点ID列表；缺省=全部在线落后节点（显式空列表会被拒绝）")


class NodeUpgradeBatchData(BaseModel):
    """批量升级回执（admin 收敛视图：列表实时看 outdated → ok 追平）。"""

    dispatched_count: int = Field(..., description="成功下发提议的节点数")
    items: list[NodeUpgradeItem] = Field(default_factory=list, description="逐节点下发结果")


class BootstrapTokenRequest(BaseModel):
    allow_mode_switch: bool = Field(False, description="允许在交互安装时选择直连或隧道")
    network_mode: Literal["direct", "tunnel"] = "direct"
    deployer: Literal["docker", "udocker", "auto"] = "docker"
    cluster_id: int = Field(..., description="集群ID")
    ttl: int | None = Field(None, description="令牌有效期（秒）")
    node_ip: str | None = Field(None, description="节点互联 IP；无终端安装时必填，交互安装时可在脚本中选择")
    container_name: str | None = Field(None, description="节点容器名，默认 llmpod-node")
    data_volume: str | None = Field(None, description="节点数据卷，可填卷名或宿主机绝对路径；默认 llmpod-node-data")
    model_host_dir: str | None = Field(
        None,
        description="宿主机模型目录；留空使用管理端配置的路径，自定义目录需已存在",
    )
    extra_mounts: list[str] | None = Field(None, description="额外挂载列表，每项格式为 宿主路径或卷名:容器路径[:mode]")
    image: str | None = Field(None, description="节点镜像，默认使用管理端当前版本")


class BootstrapTokenData(BaseModel):
    cluster_id: int | None = Field(None, description="集群ID")
    token: str | None = Field(None, description="节点引导令牌（短期 HMAC，粘贴进 curl 用）")
    expires_at: str | None = Field(None, description="Token过期时间")
    command: str | None = Field(None, description="执行命令")
