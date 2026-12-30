"""控制连接的节点注册、心跳、GPU 同步和离线处理。"""

from __future__ import annotations

import logging
import uuid
from typing import Callable, NamedTuple

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment.deployment_projection import reproject_after_node_transition
from llmpod.config.constants import GpuStatus, NodeStatus
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.models.node import Node
from llmpod.tunnel.schemas.system import GpuInfo, NodeReport
from llmpod.utils import now_utc

log = logging.getLogger("llmpod.services.node")


class Registration(NamedTuple):
    """register_node 的返回：分配/复用的 node_id + 是否首次注册。

    版本变迁（重连上报版本与库中记录不同）在函数内直接落系统审计——升级审计
    不依赖 $node_upgrade_result 送达（升级中 manager 重启/断网时靠落库变迁补齐），
    调用方无需再据返回值写审计。
    """

    node_id: str
    is_first: bool


async def register_node(
    node_id: str | None,
    cluster_id: int,
    info: NodeReport,
    db: AsyncSession,
    resolve_ip: Callable[[NodeReport, str | None], str] | None = None,
) -> Registration:
    """注册或重新注册节点（首次由 Manager 分配 UUID 并持久化）。

    ``resolve_ip`` 是 $hello 期的地址选定器（apps/manager/node_addr.resolve_node_ip）；
    传入时在本函数已加载的 Node 行上就地选定——同一次查询同时拿到「已存值」与
    更新目标，不另开 session 重读同一行。None = 直接采信 info.ip（测试/内部路径）。
    """
    is_first = not node_id
    if is_first:
        node_id = str(uuid.uuid4())

    hostname = info.hostname or "unknown"
    cpu_cores = info.cpu_cores or None
    cpu_arch = info.cpu_arch
    memory_gb = info.memory_gb or None
    capabilities = info.capabilities
    version = info.version or None

    # 查询现有节点（重连场景）
    node = None
    if not is_first:
        stmt = select(Node).where(Node.id == node_id)
        result = await db.execute(stmt)
        node = result.scalar_one_or_none()
        if node is None:
            # 重连但 DB 中查不到该 node_id（如 DB 被重置或节点数据被清理）：
            # 降级为新建，保留原 node_id 以免 Node 端配置失效
            log.warning("Reconnect with unknown node_id=%s, creating new record", node_id)

    # 地址选定（显式配置 > 已存合法值 > 自报值兜底）；已存值取自刚加载的行。
    # NOT NULL 列的补位哨兵：选定结果为空（未显式固定且自报值不可用）时落 0.0.0.0，
    # 语义=未固定——下游按地址消费处遇它即知节点未经引导固定。
    reported_ip = info.ip
    if resolve_ip is not None:
        info.ip = resolve_ip(info, node.ip if node is not None else None)
    ip = info.ip or "0.0.0.0"
    # 卡名只在「选定结果 == 自报值」时可信（自报卡名是自报 ip 的函数）：选定
    # 换用已存/显式值时自报卡名即失真 → 置 None，消费方回落显式配置与代码兜底
    net_ifname: str | None = None
    if info.ip == reported_ip:
        net_ifname = info.net_ifname or None

    version_changed = False
    ip_changed = False

    if node is not None:
        # 接入模式只在首次登记选定，重连及升级均沿用库中配置。
        info.network_mode = node.network_mode or "direct"
        # 控制连接重建不能解除运维人员设置的隧道排空状态。
        if not _tunnel_in_maintenance(node):
            node.status = NodeStatus.ONLINE
        node.hostname = hostname
        # ip 变迁落审计：互联地址是部署可达性的根，换址必须留痕（谁换的、何时、
        # 从什么值换成什么值）——地址选定只在 $hello 期发生，正常情况变迁 =
        # 操作者重新指定；静默变化即异常信号。
        if ip != node.ip:
            ip_changed = True
            previous_ip = node.ip
            node.ip = ip
        node.net_ifname = net_ifname
        node.cpu_cores = cpu_cores
        node.cpu_arch = cpu_arch
        node.memory_gb = memory_gb
        node.capabilities = capabilities
        # 版本变迁（升级完成的新容器 $hello 追平时发生）→ 落审计（升级结果的双保险）
        if version != node.version:
            version_changed = True
            previous_version = node.version
            node.version = version
    else:
        # 创建新节点（首次注册或重连降级）
        node = Node(
            id=node_id,
            cluster_id=cluster_id,
            network_mode=info.network_mode,
            hostname=hostname,
            ip=ip,
            net_ifname=net_ifname,
            status=NodeStatus.ONLINE,
            cpu_cores=cpu_cores,
            cpu_arch=cpu_arch,
            memory_gb=memory_gb,
            capabilities=capabilities,
            version=version,
        )
        db.add(node)

    if version_changed:
        await _audit_version_change(node_id, hostname, previous_version, version)
    if ip_changed:
        await _audit_ip_change(node_id, hostname, previous_ip, ip)

    await db.flush()

    # 回线恢复面：重算该节点上分片所属部署的投影（健康灯按当前容器状态与节点在
    # 线情况重新落定）。与 mark_node_offline 的重算对称。
    await reproject_after_node_transition(db, node_id)
    return Registration(node_id=node_id, is_first=is_first)


async def _audit_version_change(node_id: str, hostname: str, old: str | None, new: str | None) -> None:
    """节点版本变迁落系统审计（actor=system，admin 审计页可见）。

    独立 session 写入（与调用方业务事务隔离）；write_audit 自身兜底不抛，
    审计缺失不阻断注册。
    """
    from llmpod.services.audit_service import write_audit

    await write_audit(
        actor_type="system",
        action="upgrade",
        resource_type="node",
        resource_id=node_id,
        result="success",
        detail={"node_hostname": hostname, "previous_version": old, "version": new},
    )


async def _audit_ip_change(node_id: str, hostname: str, old: str | None, new: str | None) -> None:
    """节点互联 IP 变迁落系统审计（actor=system，admin 审计页可见）。

    与版本变迁审计同构：独立 session 写入、write_audit 兜底不抛，审计缺失不阻断注册。
    """
    from llmpod.services.audit_service import write_audit

    await write_audit(
        actor_type="system",
        action="update",
        resource_type="node",
        resource_id=node_id,
        result="success",
        detail={"node_hostname": hostname, "previous_ip": old, "ip": new},
    )


async def sync_gpus(node_id: str, gpus: list[GpuInfo], db: AsyncSession):
    """根据上报的 GPU 信息对节点的 GPU 记录进行更新或插入。

    本次上报里**不再出现**的卡置为离线，不删行：采集器遇到 KFD 歧义会整张卡不报，
    库里那行若仍是 ONLINE，调度会拿旧的渲染节点把部署落到一张已经不该用的卡上。
    行本身要留着——``deployment_gpu_assignment`` 有逻辑外键指过来，删了会丢历史。
    """
    # 已有行一次 in_ 预取建索引（$hello 重连 / GPU 集合变化热插拔都会全量跑本函数，
    # 逐卡点查是按卡数放的串行往返——16 卡节点一次注册即 16 次）
    valid_uuids = [g.uuid for g in gpus if g.uuid and g.arch]
    reported = {g.uuid for g in gpus if g.uuid}
    existing_by_uuid: dict[str, Gpu] = {}
    if valid_uuids:
        rows = (await db.execute(select(Gpu).where(Gpu.uuid.in_(valid_uuids)))).scalars()
        existing_by_uuid = {g.uuid: g for g in rows}
    for gpu_info in gpus:
        gpu_uuid = gpu_info.uuid
        if not gpu_uuid:
            continue

        # arch 是必填核心列：collector 必须上报。缺失属数据流错误，但不因单卡脏数据中断整个节点注册
        # 跳过该卡并告警，其余正常 GPU 照常 upsert，$register_ack 照发（见 bootstrap.on_hello 兜底）。
        arch = gpu_info.arch
        if not arch:
            log.warning(
                "GPU %s missing required 'arch' field, skipping (collector must report nvidia/cann/rocm/cpu)",
                gpu_uuid,
            )
            continue
        # 架构专属字段进 spec jsonb，谁关注谁读。整体覆盖写：新增键必须与旧键一起写，
        # 否则会把 soc_model 挤掉（本函数是 spec 的唯一写点，不做键级合并）。
        # None 与空串都不落键：昇腾芯片名取不到时 soc_model 是空串，要保持「无意义的值
        # 不落键」的原语义；hip_index 为 0 是有效值，照常保留
        spec: dict[str, str | int] = {}
        if gpu_info.soc_model:
            spec["soc_model"] = gpu_info.soc_model
        if gpu_info.render_node:
            spec["render_node"] = gpu_info.render_node
        if gpu_info.hip_index is not None:
            spec["hip_index"] = gpu_info.hip_index
        if gpu_info.ascend_phy_id is not None:
            spec["ascend_phy_id"] = gpu_info.ascend_phy_id

        existing = existing_by_uuid.get(gpu_uuid)

        if existing:
            existing.index = gpu_info.index
            # 重锚定 node_id 前审计——若原属主是别的节点，告警（uuid 冲突/虚拟化迁移，不再静默过户）
            if existing.node_id != node_id:
                log.warning("GPU %s re-parenting: node %s -> %s", gpu_uuid, existing.node_id, node_id)
            existing.node_id = node_id  # 重注册时把 GPU 重新锚定到当前 node
            existing.status = GpuStatus.ONLINE
            existing.arch = arch
            existing.spec = spec
            existing.name = gpu_info.name or existing.name  # 驱动升级改名/显存刷新
            existing.total_vram_gb = gpu_info.total_vram_gb or existing.total_vram_gb
            # 空串一律归一成 NULL：前端 `?? '未安装'` 只兜 null，空串会渲染成空白。
            # 末尾的 or None 还负责清掉存量行的旧空串（节点重连全量同步即自愈）。
            existing.driver_version = gpu_info.driver_version or existing.driver_version or None
        else:
            gpu = Gpu(
                uuid=gpu_uuid,
                node_id=node_id,
                index=gpu_info.index,
                name=gpu_info.name or "Unknown GPU",
                arch=arch,
                spec=spec,
                total_vram_gb=gpu_info.total_vram_gb,
                driver_version=gpu_info.driver_version or None,  # 空串归一 NULL（见更新分支注释）
                status=GpuStatus.ONLINE,
            )
            db.add(gpu)

    # 本次未上报的本节点卡 → 离线。只置状态不删行（assignment 有逻辑外键指过来）。
    # 与 mark_node_offline 的分工：那条是节点整体掉线时的全量置离线，这条管「节点
    # 还在、卡没了」（采集器因歧义丢卡）。用 reported 而不是 valid_uuids：缺 arch 的
    # 脏数据也算「这次报过」，不该被当成消失。
    dropped = [
        row
        for row in (await db.execute(select(Gpu).where(Gpu.node_id == node_id))).scalars()
        if row.uuid not in reported and row.status != GpuStatus.OFFLINE
    ]
    if dropped:
        log.warning("节点 %s 的 GPU 本次未上报，置为离线：%s", node_id, ", ".join(r.uuid for r in dropped))
    for row in dropped:
        row.status = GpuStatus.OFFLINE

    await db.flush()


def _tunnel_in_maintenance(node: Node) -> bool:
    return node.network_mode == "tunnel" and node.status in (NodeStatus.MAINTENANCE, NodeStatus.DRAINED)


async def mark_node_offline(node_id: str, db: AsyncSession):
    """将节点及其 GPU 标记为离线。"""
    # 卸载回执后立即断连时，与删除流程按相同顺序锁定节点再操作 GPU。
    stmt = select(Node).where(Node.id == node_id).with_for_update()
    result = await db.execute(stmt)
    node = result.scalar_one_or_none()
    if node and not _tunnel_in_maintenance(node):
        node.status = NodeStatus.OFFLINE

    # 将 GPU 标记为离线
    gpu_stmt = select(Gpu).where(Gpu.node_id == node_id, Gpu.status != GpuStatus.OFFLINE)
    gpu_result = await db.execute(gpu_stmt)
    for gpu in gpu_result.scalars():
        gpu.status = GpuStatus.OFFLINE

    await db.flush()

    # 重算投影：节点状态只驱动部署健康灯降级（运维信号）。端点是否摘流不跟节点
    # 通道走——node agent 的 WS 与引擎进程是两回事，网关直连引擎端口，误摘流会让
    # 一次计划内的节点升级造成整条路由不可用。引擎死活只认容器上报状态与网关真实
    # 请求失败（选择器熔断），见 deployment_projection 模块 docstring。
    await reproject_after_node_transition(db, node_id)


async def touch_node_heartbeat(node_id: str, db: AsyncSession, version: str | None = None) -> None:
    """更新 Node.last_heartbeat_at（让该索引列活起来，DB 节点列表与内存口径一致）。

    on_heartbeat 每跳调一次：单行 UPDATE（无需先 SELECT 加载 ORM 对象）。on_hello 首次也设。
    ``version`` 非空时顺带落库（心跳也带版本——升级追平后即使不重连，列表也立即翻新；
    与库中相同时 UPDATE 无变化，零成本）。
    """
    values: dict = {"last_heartbeat_at": now_utc()}
    if version:
        values["version"] = version
    await db.execute(update(Node).where(Node.id == node_id).values(**values))
