"""GPU 信息采集子包：多厂商采集器分发器。

``REGISTRY`` 是本子包唯一的厂商登记处（厂商采集器实例，按顺序执行）。
``collect_gpu_info()`` 作为统一入口，按 ``REGISTRY`` 顺序探测，第一个
``is_available()`` 通过的厂商被采集，并对结果做全局 ``index`` 重排（0..N-1）。

厂商锁定：首个探测成功的厂商锁定后，本进程后续轮次只探测、采集该厂商，
其余厂商不再探测。节点的 GPU 硬件装机时即确定（后期临时加卡、多厂商共存
都不是实际场景），而厂商采集器会越加越多——不锁定的话，无该厂商硬件的
节点每 60 秒重试一次探测，探测开销和日志量随厂商数线性增长。锁定与「整轮
无可用厂商」都会记录一条日志。锁定只在进程内存中持有、不落盘：重启后首轮
采集几秒内重新锁定；落盘反而会在机器换卡后对着旧厂商空转、报不出新硬件。

为避免高频 ``$heartbeat``（默认 10 秒）反复走一遍驱动查询（Ascend 的 DCMI
调用每卡若干次 ioctl，NVIDIA 的 NVML 亦然），``collect_gpu_info()`` 带 TTL
缓存（默认 30 秒）：缓存命中时直接返回副本，不触发实际采集；缓存失效才重新采集。

新增厂商支持只需：

1. 新建 ``<vendor>.py``，实现 :class:`GpuCollectorBase` 子类（声明 ``vendor``
   与 ``arch``，实现 ``probe_available`` 与 ``collect``）
2. 在下面 ``REGISTRY`` 里追加一个该采集器实例

绑定库（如 ``dcmi.py``）与采集器同目录平铺即可；只有当某个绑定本身需要多个
文件、或是整份引入的第三方代码时，才值得升格成自己的子包。
"""

from __future__ import annotations

import logging
import time

from llmpod.apps.node.collectors.gpu.amd import AmdCollector
from llmpod.apps.node.collectors.gpu.ascend import AscendCollector
from llmpod.apps.node.collectors.gpu.base import GpuCollectorBase
from llmpod.apps.node.collectors.gpu.nvidia import NvidiaCollector
from llmpod.tunnel.schemas.system import GpuInfo

log = logging.getLogger("llmpod.apps.node.collectors.gpu")

# 厂商采集器登记处。顺序即执行顺序，也决定未加区分的 index 先后。
REGISTRY: tuple[GpuCollectorBase, ...] = (
    NvidiaCollector(),
    AscendCollector(),
    AmdCollector(),
)

# 已锁定的厂商（None = 尚未锁定，等首个探测成功的厂商）。
_pinned_vendor: str | None = None
# 「整轮无可用厂商」的提示只记一次日志，之后的周期重试保持静默
_no_vendor_logged: bool = False

__all__ = [
    "collect_gpu_info",
    "clear_gpu_cache",
    "REGISTRY",
    "GpuCollectorBase",
]

# ---- TTL 缓存（降频 GPU 采集，避免每次心跳都走一遍驱动查询）----
_GPU_CACHE_TTL: float = 30.0  # 缓存有效期（秒）；设 0 禁用缓存
_gpu_cache: list[GpuInfo] = []
_gpu_cache_ts: float = 0.0


def clear_gpu_cache() -> None:
    """清空 GPU 采集缓存与厂商锁定。主要用于单测隔离。"""
    global _gpu_cache, _gpu_cache_ts, _pinned_vendor, _no_vendor_logged
    _gpu_cache = []
    _gpu_cache_ts = 0.0
    _pinned_vendor = None
    _no_vendor_logged = False


def collect_gpu_info() -> list[GpuInfo]:
    """返回可用的 GPU 列表。注册与心跳用 collect_gpu_inventory 区分缺报和空清单。"""
    return collect_gpu_inventory() or []


def collect_gpu_inventory() -> list[GpuInfo] | None:
    """采集 GPU 信息并返回（带 TTL 缓存 + 厂商锁定）。

    - 带 TTL 缓存（默认 30 秒）：缓存命中返回副本，不触发实际采集；
      缓存失效才重新采集。高频 heartbeat 场景下大幅减少驱动查询次数。
    - 厂商锁定：只走已锁定的厂商；未锁定时按 ``REGISTRY`` 顺序找第一个
      可用的厂商并锁定，其余厂商不再探测（见模块头「厂商锁定」）。
    - 对 ``index`` 做全局重排（0..N-1）。
    """
    global _gpu_cache, _gpu_cache_ts

    from llmpod.config.settings import settings

    if settings.node_cpu_only:
        return []
    now = time.time()
    # 注意：用 _gpu_cache_ts > 0 而非 _gpu_cache 真值判断命中，
    # 否则空结果（无 GPU）会让缓存永远失效，每次 heartbeat 都重新采集。
    if _GPU_CACHE_TTL > 0 and _gpu_cache_ts > 0 and (now - _gpu_cache_ts) < _GPU_CACHE_TTL:
        # 缓存命中：返回副本，避免调用方修改缓存内对象
        return [g.model_copy() for g in _gpu_cache]

    gpus = _collect_gpu_info_uncached()
    if gpus is None:
        return None  # 采集异常不缓存为无卡，下一轮可直接重试。
    # 缓存副本（与返回值独立）：调用方修改返回值不影响缓存快照
    _gpu_cache = [g.model_copy() for g in gpus]
    _gpu_cache_ts = now
    return gpus


def _collect_gpu_info_uncached() -> list[GpuInfo] | None:
    """实际采集逻辑（无缓存）。

    未锁定时按 ``REGISTRY`` 顺序探测，第一个可用的厂商锁定并采集，其余
    厂商本轮即不再探测；已锁定时只走锁定厂商。单个采集器探测抛异常只
    记日志跳过，不影响其它厂商；锁定厂商的 ``collect()`` 抛异常也只记
    日志、下轮重试，不回头扫其它厂商。
    """
    global _pinned_vendor, _no_vendor_logged

    gpus: list[GpuInfo] = []
    for collector in REGISTRY:
        # 已锁定：跳过锁定厂商之外的所有厂商（不探测、不采集）
        if _pinned_vendor is not None and collector.vendor != _pinned_vendor:
            continue
        try:
            if not collector.is_available():
                continue
        except Exception as e:
            log.warning("%s GPU 探测异常: %s", collector.vendor or "?", e)
            continue
        if _pinned_vendor is None:
            _pinned_vendor = collector.vendor
            log.info("GPU 厂商已锁定: %s，后续仅采集该厂商，其余厂商不再探测", collector.vendor)
        try:
            gpus.extend(collector.collect())
        except Exception as e:
            log.warning("%s GPU collection failed: %s", collector.vendor or "?", e)
            return None
        break

    # 未锁定状态下整轮无可用厂商（无卡节点或驱动未就绪）：提示一次，
    # 之后按探测重试节奏静默重试，等任一厂商成功即锁定
    if not gpus and _pinned_vendor is None and not _no_vendor_logged:
        _no_vendor_logged = True
        log.info("未探测到可用 GPU 厂商，将继续周期性重试探测（无卡或驱动未就绪时为常态）")

    # 全局重排 index（0..N-1），兜底厂商自身编号不连续的情况
    for i, g in enumerate(gpus):
        g.index = i

    return gpus
