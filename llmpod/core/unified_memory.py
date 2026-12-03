"""显存内存一体（统一内存）GPU 的型号判定与显存占比上限。

GB10（DGX Spark 一类）的 GPU 没有独立显存，显存池就是主机内存（同一块 LPDDR5x，
CPU 与 GPU 共享）。NVML 对这类 iGPU 查不到显存（``nvidia-smi`` 的 memory.total 报
Not Supported），节点采集用它判定「显存查询为 0 时要不要用主机内存补」，管理端容量
测算用它判定「这张卡的显存占比上限」——两个问题问的是同一件事，判定只在这一个
模块做，不往库表落标志（``Gpu.name`` 随时可重新派生，落一份布尔列反而会出现
「容量与内存拓扑互相矛盾」的行）。
"""

from __future__ import annotations

import re

# 统一内存型号清单（按型号名整词匹配）。刻意用显式清单而不是型号前缀规则：
# GB100 是独立显卡，任何为 GB10 写的前缀规则都会把它误判成统一内存，把主机
# 内存量当显存容量放行；反过来统一内存卡被当成独显则会按「主机 OS 不需要
# 内存」的口径排布部署。两个方向的错都会造成实际部署失败，宁可漏判——
# 新型号进来清单加一项即可，漏判时采集侧表现为显存 0，不会被误放行。
UNIFIED_MEMORY_GPU_MODELS: tuple[str, ...] = ("GB10",)

# 统一内存卡的显存占比上限。引擎（如 vLLM ``--gpu-memory-utilization``）按占比
# 从统一内存池分配权重与 KV，占比之外要养整个主机 OS 与 CPU 侧全部进程，需求
# 随机器规模走，所以预留按比例（20%）而非常数；独显沿用各调用处的平台默认
# 占比（0.9，见 resource_ledger.DEFAULT_GPU_MEMORY_UTILIZATION，此处不 import
# 它——本模块被节点进程引用，不能依赖 manager 侧模块）。
UNIFIED_MEMORY_UTILIZATION = 0.8

_TOKEN_SPLIT = re.compile(r"[^0-9A-Za-z]+")


def is_unified_memory_gpu(name: str | None) -> bool:
    """该 GPU 型号是否显存内存一体（显存池 = 主机内存）。

    按型号名整词匹配（大小写不敏感）：``NVIDIA GB10`` / ``GB10`` 命中，
    ``GB100``（独显芯片）不命中——型号名里不可靠的是片段，整词比较把片段
    误伤关掉。
    """
    if not name:
        return False
    tokens = {t.upper() for t in _TOKEN_SPLIT.split(name) if t}
    return any(model in tokens for model in UNIFIED_MEMORY_GPU_MODELS)


def vram_utilization_for(name: str | None, default_util: float) -> float:
    """这张卡的显存占比上限：统一内存卡 0.8，其余用调用方的默认值（独显 0.9）。"""
    if is_unified_memory_gpu(name):
        return UNIFIED_MEMORY_UTILIZATION
    return default_util


def clamp_vram_utilization(util: float | None, name: str | None) -> float | None:
    """把生效显存占比按卡封顶（统一内存卡压到 ≤0.8；独显原样返回）。

    统一内存卡且未设占比时返回 0.8（而不是 None）——None 落到引擎侧会让
    vLLM 按它自己的默认 0.9 从统一内存池拿走九成，主机 OS 被挤掉。
    """
    if not is_unified_memory_gpu(name):
        return util
    if util is None:
        return UNIFIED_MEMORY_UTILIZATION
    return min(util, UNIFIED_MEMORY_UTILIZATION)
