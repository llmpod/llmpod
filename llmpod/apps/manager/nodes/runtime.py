"""读取节点连接与心跳缓冲。保留原始精度，展示时由调用方取整。"""

from typing import NamedTuple

from llmpod.apps.manager.buffers import SystemStatus
from llmpod.tunnel.schemas.system import GpuInfo, TUNNEL_VERSION_ERROR


class NodeRuntime(NamedTuple):
    control_online: bool | None
    upgrade_message: str | None
    tunnel_error: str | None
    system: SystemStatus | None


def node_runtime(node_id: str, network_mode: str) -> NodeRuntime | None:
    """控制连接、隧道兼容性与主机指标独立于数据库中的运维状态。"""
    try:
        from llmpod.apps.manager.app import node_hub, system_buffer
    except Exception:
        return None  # Manager 模块不可用时跳过实时装配

    live = node_hub.get(node_id) if node_hub is not None else None
    tunnel_error = None
    if network_mode == "tunnel" and live:
        tunnel_error = live.tunnel_error
        if live.info and not live.info.supports_data_tunnel:
            tunnel_error = TUNNEL_VERSION_ERROR
    return NodeRuntime(
        control_online=live is not None if node_hub is not None else None,
        upgrade_message=live.upgrade_message if live else None,
        tunnel_error=tunnel_error,
        system=system_buffer.get(node_id) if system_buffer is not None else None,
    )


def gpu_readings(node_ids: set[str]) -> dict[str, list[GpuInfo]] | None:
    """按节点读取最近一次 GPU 上报，缓冲未启动时返回空映射，模块不可用时跳过装配。"""
    try:
        from llmpod.apps.manager.app import gpu_buffer
    except Exception:
        return None
    if gpu_buffer is None:
        return {}
    return {nid: gpu_buffer.get(nid) for nid in node_ids}


def node_gpu_summaries(node_ids: set[str]) -> dict[str, dict]:
    """从 Manager 实时缓冲取每节点 GPU 摘要（未取整的原始聚合值）。

    消费方两处：节点列表 runtime 装配（展示前取整）与大屏集群池（按卡数加权后再
    取整）；缓冲不可用（Manager 未初始化/单测未起缓冲）返回空 dict，调用方按
    「无实时数据」处理。离线/无缓冲节点不在结果中。
    """
    result: dict[str, dict] = {}
    for nid, gpus in (gpu_readings(node_ids) or {}).items():
        if not gpus:
            continue
        result[nid] = {
            "gpu_count": len(gpus),
            "gpu_utilization": sum(g.utilization for g in gpus) / len(gpus),
            "used_vram_gb": sum(g.used_vram_gb for g in gpus),
            "total_vram_gb": sum(g.total_vram_gb for g in gpus),
        }
    return result
