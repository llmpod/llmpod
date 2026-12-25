"""调度器 I/O model：GpuCandidate（输入候选）/ PlacementPrefs（调度偏好）/ GpuAssignment（输出分配）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class GpuCandidate(BaseModel):
    """调度候选 GPU（在线 GPU 投影，供 GpuScheduler 消费）。"""

    model_config = ConfigDict(extra="forbid")

    uuid: str
    node_id: str
    index: int
    arch: str
    total_vram_gb: float
    status: str
    name: str = ""  # GPU 型号（catalog 匹配用）
    driver_version: str | None = None  # 驱动/CANN 版本（catalog 匹配用）
    ascend_phy_id: int | None = None  # 昇腾 Docker 物理设备号
    # AMD 专用：渲染设备节点（从 Gpu.spec 扩展槽读出）。rocm 部署靠它逐卡注入设备
    # 节点，缺则引擎侧 fail-closed 拒绝创建。可见性不注入变量（vLLM 会对其 int() 崩），
    # 收窄靠设备直通。
    render_node: str | None = None
    # 心跳实时已用显存（含平台外进程）：容量过滤的「物理可用」闸门用。None = 无实时
    # 数据（节点未上报/心跳未起）——此时乐观按整卡空闲，与账本口径一致。
    used_vram_gb: float | None = None
    # 所在节点 CPU 架构（如 x86_64 / aarch64；空 = 节点未上报）。跨机引擎的分片
    # 不得横跨 amd64/arm64——同一实例共用一个镜像 ref、跑同一套分布式通信栈，
    # 混排要到拉镜像或 rendezvous 阶段才暴露。跨机组合与手选校验共用本字段。
    cpu_arch: str = ""


class PlacementPrefs(BaseModel):
    """调度软偏好与架构回落序（建部署 / 扩容 / 预检三处唯一的装配口径）。

    三个字段都是「不改变可行性、只改变可行解之间选谁」的输入，缺省即「无偏好、单架构」。
    收成一个对象是为了让调用方**一次装配、一处传递**：散成三个可选 kwarg 时，漏传其中之一
    不会报错，只会静默退化（历史 bug：建部署没传 ``arch_order`` → 混插集群永远只算默认架构）。

    - ``arch_order``：逐引擎架构回落序（非空时首选架构放不下才落后面的，异构副本用）；
      ``None``=未给（只用单架构 ``arch``），空元组=上游架构闸门淘汰了全部候选（内核直接否决）。
    - ``locality_node_ids``：已有模型文件的节点（本地性加分，调度到该节点即免一次下发）。
    - ``card_state``：卡的部署痕迹（uuid → ``CardState``），无痕迹的卡优先被选中。
    - ``allow_mixed_cpu_arch``：允许跨机分片横跨 CPU 架构（amd64/arm64 混排）。仅 force
      部署置位——默认跨机组合只在同 CPU 架构节点间生成，混排集群强推时放开由用户自担
      （镜像/分布式栈大概率跑不起来，失败后置到拉镜像或容器启动阶段）。
    """

    model_config = ConfigDict(extra="forbid")

    arch_order: tuple[str, ...] | None = None
    locality_node_ids: frozenset[str] = frozenset()
    card_state: dict[str, str] = Field(default_factory=dict)
    allow_mixed_cpu_arch: bool = False


class NodeCandidate(BaseModel):
    """CPU / 混合 offload 的调度候选节点（在线节点投影，内存口径）。"""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    hostname: str = ""
    ip: str = ""
    memory_gb: float = 0.0  # 节点总内存（system_buffer 实时值优先，缺省回退 DB Node.memory_gb）
    # 心跳实时已用内存（None=未上报/总量走了 DB 回退——内存物理闸跳过，与显存侧同语义）。
    # 统一内存节点（GB10）的 CPU 形态求解靠它挡「主机已被外部进程吃掉仍被放行」
    ram_used_gb: float | None = None


class GpuAssignment(BaseModel):
    """单 instance 的 GPU 分配结果。"""

    model_config = ConfigDict(extra="forbid")

    instance_id: str
    node_id: str
    gpu_uuids: list[str]
    vram_gb: float
    gpu_memory_utilization: float | None = None  # 生效显存占比（编排器解析；持久化写默认 0.9）
    allocated: dict[str, float] = {}  # uuid → 预留 GB（逐卡 = 生效占比×total）
