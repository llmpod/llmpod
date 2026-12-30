"""节点采集与部署测算共用的硬件型号识别。

GB10 等设备的显存与主机内存共用物理容量。NVML 无法报告显存总量时，
节点据此判断是否使用主机内存容量。部署侧也按同一型号规则识别共享内存池。
"""

from __future__ import annotations

import re

# 统一内存型号清单（按型号名整词匹配）。刻意用显式清单而不是型号前缀规则：
# GB100 是独立显卡，任何为 GB10 写的前缀规则都会把它误判成统一内存，把主机
# 内存量当显存容量放行；反过来统一内存卡被当成独显则会按「主机 OS 不需要
# 内存」的口径排布部署。两个方向的错都会造成实际部署失败，宁可漏判——
# 新型号进来清单加一项即可，漏判时采集侧表现为显存 0，不会被误放行。
UNIFIED_MEMORY_GPU_MODELS: tuple[str, ...] = ("GB10",)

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


ASCEND_A3_PATTERN = re.compile(r"(?:910C\d*|A3|9362|9391)\b", re.IGNORECASE)


def ascend_chip_name(name: str, variant: str) -> str:
    """部分 910 驱动只在 NPU Name 给出具体型号。"""
    if name != "Ascend910" or not variant or variant in ("-", "N/A", "Unknown"):
        return name
    return f"Ascend910_{variant}" if variant.isdecimal() else variant
