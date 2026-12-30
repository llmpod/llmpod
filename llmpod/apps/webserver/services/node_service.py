"""节点和 GPU 列表、详情的关联字段与实时指标装配。"""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.node_upgrade_service import version_status_of
from llmpod.apps.manager.nodes.runtime import gpu_readings, node_gpu_summaries, node_runtime
from llmpod.apps.webserver.schemas.out_models import GpuRuntimeOut
from llmpod.apps.webserver.services.cluster_service import get_cluster_name_map
from llmpod.core.tunnel_status import parse_status, status_key
from llmpod.db import get_redis
from llmpod.models.cluster import Cluster
from llmpod.models.gpu import Gpu
from llmpod.models.node import Node


async def get_gpu_host_map(db: AsyncSession, gpu_ids: list[int]) -> dict[int, dict]:
    """批量取 ``gpu_id → {node_hostname, cluster_id, cluster_name}``。

    一条 join：gpu → node → cluster。未出现的 gpu_id 由调用方补空。
    """
    if not gpu_ids:
        return {}
    stmt = (
        select(Gpu.id, Node.hostname, Node.cluster_id, Cluster.name)
        .join(Node, Node.id == Gpu.node_id)
        .outerjoin(Cluster, Cluster.id == Node.cluster_id)
        .where(Gpu.id.in_(gpu_ids))
    )
    mapping: dict[int, dict] = {}
    for gid, hostname, cluster_id, cluster_name in (await db.execute(stmt)).all():
        mapping[gid] = {
            "node_hostname": hostname,
            "cluster_id": cluster_id,
            "cluster_name": cluster_name,
        }
    return mapping


async def enrich_gpus(db: AsyncSession, gpus: list[Gpu]) -> list[Gpu]:
    """把每个 GPU 的 node_hostname / cluster_id / cluster_name 批量回填到 ORM 实例上。"""
    if not gpus:
        return gpus
    mapping = await get_gpu_host_map(db, [g.id for g in gpus])
    for g in gpus:
        info = mapping.get(g.id, {})
        g.node_hostname = info.get("node_hostname")
        g.cluster_id = info.get("cluster_id")
        g.cluster_name = info.get("cluster_name")
    return gpus


async def enrich_nodes(db: AsyncSession, nodes: list[Node]) -> list[Node]:
    """把每个节点的 cluster_name 批量回填到 ORM 实例上（复用 cluster_service 的名称映射）。"""
    if not nodes:
        return nodes
    cluster_ids = list({n.cluster_id for n in nodes})
    names = await get_cluster_name_map(db, cluster_ids)
    for n in nodes:
        n.cluster_name = names.get(n.cluster_id)
    return nodes


def enrich_nodes_runtime(nodes: list[Node]) -> list[Node]:
    """把在线节点的实时资源使用摘要（CPU/内存/磁盘/GPU）回填到 ORM 实例的 ``runtime``。

    数据源是 Manager 进程内的实时缓冲（心跳镜像），非 DB——DB 只存静态资产。离线节点
    无缓冲 → ``runtime=None``（前端据此区分「离线/无数据」）。
    """
    if not nodes:
        return nodes
    gpu_summaries = node_gpu_summaries({n.id for n in nodes})

    for n in nodes:
        status = node_runtime(n.id, n.network_mode)
        if status is None:
            return nodes
        n.control_online = status.control_online
        n.upgrade_message = status.upgrade_message
        n.tunnel_error = status.tunnel_error
        runtime: dict = {}

        system = status.system
        if system is not None:
            runtime.update(
                cpu_percent=system.cpu_percent,
                memory_used_gb=system.memory_used_gb,
                memory_percent=system.memory_percent,
                disk_total_gb=system.disk_total_gb,
                disk_used_gb=system.disk_used_gb,
                disk_percent=system.disk_percent,
            )

        # GPU 实时（逐卡聚合：数量 / 核心利用率均值 / 显存求和；展示取整）
        rt = gpu_summaries.get(n.id)
        if rt is not None:
            runtime.update(
                gpu_count=rt["gpu_count"],
                gpu_utilization=round(rt["gpu_utilization"], 1),
                used_vram_gb=round(rt["used_vram_gb"], 2),
                total_vram_gb=round(rt["total_vram_gb"], 2),
            )

        n.runtime = runtime if runtime else None
    return nodes


def enrich_nodes_version_status(nodes: list[Node]) -> list[Node]:
    """把每个节点的版本比对结果回填到 ORM 实例的 ``version_status``（节点列表/详情输出前调用）。"""
    for n in nodes:
        n.version_status = version_status_of(n.version)
    return nodes


def enrich_gpus_runtime(gpus: list[Gpu]) -> list[Gpu]:
    """把每张 GPU 的实时指标摘要（显存 / 利用率 / 温度 / 功耗）回填到 ORM 实例的 ``runtime``。

    与 ``enrich_nodes_runtime`` 同一机制（Manager 进程内实时缓冲，心跳镜像），粒度为逐卡。
    缓冲无该卡数据（节点离线 / 未上报）→ ``runtime=None``（前端据此区分「离线/无数据」）。
    Manager 生命周期外（如导入边界、单测未起缓冲）时整体跳过，不抛错。
    """
    if not gpus:
        return gpus
    readings = gpu_readings({g.node_id for g in gpus})
    if readings is None:
        return gpus
    for g in gpus:
        info = next((i for i in readings.get(g.node_id, ()) if i.uuid == g.uuid), None)
        g.runtime = (
            GpuRuntimeOut(
                used_vram_gb=round(info.used_vram_gb, 2),
                memory_utilization=round(info.memory_utilization, 1),
                utilization=round(info.utilization, 1),
                temperature=info.temperature,
                fan_speed=info.fan_speed,
                power_draw_w=round(info.power_draw_w, 1),
                power_limit_w=round(info.power_limit_w, 1),
                sm_clock_mhz=info.sm_clock_mhz,
                mem_clock_mhz=info.mem_clock_mhz,
                process_count=info.process_count,
            )
            if info is not None
            else None
        )
    return gpus


async def enrich_tunnel_status(nodes: list[Node]) -> None:
    tunnels = [n for n in nodes if getattr(n, "network_mode", None) == "tunnel"]
    if not tunnels:
        return
    try:
        async with asyncio.timeout(1):
            states = await get_redis().mget([status_key(n.id) for n in tunnels])
    except Exception:
        states = [None] * len(tunnels)
    for node, state in zip(tunnels, states):
        node.tunnel_status, node.tunnel_observed_at = parse_status(state)
