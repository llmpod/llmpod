"""AMD GPU 采集器：只读内核 amdgpu 驱动暴露的 sysfs，不依赖宿主 ROCm 用户态。

为什么只读内核 ABI：AMD 的 ROCm 用户态是随推理镜像分发的，宿主可能根本没装
ROCm（云主机、精简宿主、发行版自带老版本的机器）。任何依赖宿主 ``rocm-smi``
或 libamd_smi 的采集在那些机器上会直接失效，所以显存/利用率/温度/功耗一律
从 ``/sys/class/drm/card*/device`` 与 ``hwmon`` 读，架构与渲染设备映射从
``/sys/class/kfd/kfd/topology`` 读。

驱动版本同理不碰宿主用户态：amdgpu 不导出 MODULE_VERSION（主流发行版内核
``/sys/module/amdgpu/version`` 不存在），唯一稳定来源是内核日志的初始化行
``[drm] Initialized amdgpu 3.64.0 for ...``。节点容器以 privileged 运行
（与昇腾同一约束），``dmesg`` 可读；日志轮转或读取失败时按字段级降级留空。

两条容易踩的坑（真机实测）：

1. **渲染节点号 ≠ 内核 card 号**。同机若有虚拟显卡，两边编号会错位（实测
   virtio 占 ``card1 → renderD128``、AMD 卡是 ``card0 → renderD129``）。渲染
   节点只能取 KFD 拓扑里记录的 ``drm_render_minor``。
2. **KFD 的 0 号节点是 CPU 节点**（``vendor_id 0``），GPU 节点从 1 号起。
   HIP 序号必须先按 ``vendor_id != 0`` 过滤再排序，按目录名取会整体错一位。

采集口径与其它厂商一致：一行一块卡；字段级降级（单个文件读不到只丢该字段，
不丢整卡）。唯一例外是 ``unique_id``：它是部署按卡收窄（HIP_VISIBLE_DEVICES 的
``GPU-<uuid>``）的唯一身份，读不到的卡整张不报——带占位身份进调度池的卡无法
被精确收窄，会抢占同机其它部署的卡。
"""

from __future__ import annotations

import logging
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from llmpod.apps.node.collectors.gpu.base import GpuCollectorBase
from llmpod.apps.node.collectors.gpu.probe import device_nodes, pci_vendor_present
from llmpod.tunnel.schemas.system import GpuInfo

log = logging.getLogger("llmpod.apps.node.collectors.gpu.amd")

_GB = 1024**3
# sysfs 的 hwmon 单位：温度是毫摄氏度、功耗是微瓦（与 GpuInfo 的 ℃ / W 差两个数量级）
_MILLI = 1000
_MICRO = 1_000_000

# AMD 的 PCI vendor id
_PCI_VENDOR_AMD = "0x1002"

# 计算设备节点 + 渲染设备节点（容器没做设备直通时，驱动侧也拿不到数据）
_AMD_DEVICE_PATTERNS = ("kfd", "dri/renderD*")

# 路径常量：单测通过 monkeypatch 指向临时目录（与 probe.py 同法）
_DRM_CLASS_DIR = Path("/sys/class/drm")
_KFD_NODES_DIR = Path("/sys/class/kfd/kfd/topology/nodes")
# dkms/自编译内核会导出 MODULE_VERSION；发行版内核通常没有，读不到走 dmesg
_SYS_MODULE_VERSION = Path("/sys/module/amdgpu/version")

# 内核日志的 amdgpu 初始化行：新格式 `Initialized amdgpu 3.64.0 for 0000:07:00.0`，
# 老格式 `Initialized amdgpu 3.35.0 20150101 for ...`（日期在版本之后）。正则匹配
# 版本号本身（而非「for 前一个 token」），两种格式通吃。
_AMDGPU_INIT_LINE = re.compile(r"Initialized amdgpu (\d+\.\d+\.\d+)")


# 缓存值（None = 未解析成功过）。模块级变量与 collect_gpu_info 的 TTL 缓存同风格，
# 单测经 fake_sysfs fixture 重置。
_driver_version_cache: str | None = None


def _read_kernel_driver_version() -> str:
    """内核 amdgpu 驱动版本：sysfs 导出时优先，否则解析 dmesg 初始化行，都没有留空。

    同一次开机驱动版本不变，成功值进程内缓存（高频心跳不反复拉 dmesg）；
    失败不缓存——dmesg 可能短暂不可读（如节点早于日志注入启动），下次重试。
    """
    global _driver_version_cache
    if _driver_version_cache:
        return _driver_version_cache

    version = _read_text(_SYS_MODULE_VERSION) or _parse_driver_version(_dmesg_text())
    if version:
        _driver_version_cache = version
    return version


def _dmesg_text() -> str:
    """读内核日志文本；dmesg 不存在、被拒（dmesg_restrict）或超时一律返回空串。"""
    try:
        proc = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    # 被拒时 stdout 本就是空串，但显式按退出码兜住，不依赖这个巧合
    return proc.stdout if proc.returncode == 0 else ""


def _parse_driver_version(text: str) -> str:
    """从 dmesg 文本提取 amdgpu 驱动版本；无匹配返回空串。"""
    match = _AMDGPU_INIT_LINE.search(text)
    return match.group(1) if match else ""


# location key 的两种「无效值」：槽位地址解析失败 / KFD properties 缺字段（_to_int 回落 0）。
# 它们不是真实的 PCI 位置，不能当同卡判据——否则一台拓扑字段不全的机器会被判成整批歧义。
_INVALID_LOCATION = (-1, -1)
_MISSING_LOCATION = (0, 0)

# PCI 设备号 → 商用型号名。RDNA4 级别的卡不提供 product_name 属性，型号名只能
# 靠这张表；未收录时回退「AMD GPU + 设备号」的确定性写法（不调用宿主命令行）。
_DEVICE_NAMES: dict[str, str] = {
    "0x7551": "AMD Radeon AI PRO R9700",
}


class AmdCollector(GpuCollectorBase):
    """AMD GPU 采集器（基于 amdgpu 内核驱动 sysfs）。

    ``probe_available()`` 逐层确认：PCI 上确有 AMD 设备 → 计算设备与渲染设备
    节点已直通进容器 → KFD 拓扑可读。三者在容器缺设备或驱动未绑定时会分别失败，
    分开判定才能把「机器上没卡」与「容器没直通」区分开。
    """

    vendor = "amd"
    arch = "rocm"  # 软件栈名（AMD 的软件栈叫 ROCm）

    def probe_available(self) -> bool:
        # 从最便宜的一层往上判：两次 glob 在非 AMD 节点上即刻返回，不必为此做一轮
        # 全量 PCI 扫描（那要列目录并逐个读 vendor，且每 60s 重试一次）。
        devices = device_nodes(_AMD_DEVICE_PATTERNS)
        if not any(d.endswith("/kfd") for d in devices) or not any("renderD" in d for d in devices):
            log.debug("no /dev/kfd or /dev/dri/renderD* (got %s), AMD GPU collection disabled", devices)
            return False

        if not _KFD_NODES_DIR.is_dir():
            log.debug("KFD topology not readable at %s, AMD GPU collection disabled", _KFD_NODES_DIR)
            return False

        if pci_vendor_present(_PCI_VENDOR_AMD) is False:
            log.info("no AMD PCI device (vendor %s), skipping sysfs probe", _PCI_VENDOR_AMD)
            return False
        return True

    def collect(self) -> list[GpuInfo]:
        """采集所有 AMD 独显；一块都取不到时返回空列表。"""
        # 先枚举卡：机器上没有 AMD 卡时不必读 KFD 拓扑与驱动版本（前者若干次文件读，后者一次 dmesg 子进程）
        cards = list(_iter_amd_cards())
        if not cards:
            return []

        nodes = _read_kfd_nodes()
        # 同一 PCI 位置出现多个 KFD 节点时，字典建表会静默取后写的那条：被覆盖的卡仍
        # 占一个 HIP 序号，却拿到别人的渲染节点——等于把错卡注入容器。这种情况只可能
        # 来自异常的拓扑（虚拟化 / 驱动复用），宁可整张卡不报，也不带错数据上线。
        # 逐卡跳过时打一条告警（带可读 PCI 槽位），这里不再重复聚合播报。
        ambiguous = _ambiguous_locations(nodes)
        by_location = {node.location_key: node for node in nodes}
        # 内核 amdgpu 驱动版本（与 NVIDIA 的 NVML 驱动版本同口径）；取不到留空，
        # catalog 对 AMD 条目不做驱动门控
        driver_version = _read_kernel_driver_version()

        gpus: list[GpuInfo] = []
        for card_dir in cards:
            try:
                gpu = self._collect_card(card_dir, by_location, ambiguous, driver_version, len(gpus))
            except Exception as error:  # 单卡失败不影响同机其它卡
                log.warning("AMD card %s collection failed: %s", card_dir.name, error)
                continue
            if gpu is not None:
                gpus.append(gpu)
        return gpus

    # ---- 内部辅助 ----

    def _collect_card(
        self,
        card_dir: Path,
        by_location: dict[tuple[int, int], _KfdNode],
        ambiguous: set[tuple[int, int]],
        driver_version: str,
        index: int,
    ) -> GpuInfo | None:
        """采集一块卡；专用显存为零（核显/APU）、拓扑位置有歧义或读不到 unique_id 时返回 None，不上报。"""
        dev = card_dir / "device"
        total_bytes = _read_int(dev / "mem_info_vram_total")
        if total_bytes <= 0:
            log.debug("%s has no dedicated VRAM (%s bytes), not reported as compute card", card_dir.name, total_bytes)
            return None

        used_bytes = _read_int(dev / "mem_info_vram_used")
        device_id = _read_text(dev / "device").lower()
        slot = _read_pci_slot(dev)

        location = _location_key(slot) if slot else None
        if location is not None and location in ambiguous:
            log.warning("AMD card %s 的 PCI 位置 %s 在 KFD 拓扑中重复，跳过该卡", card_dir.name, slot)
            return None

        node = by_location.get(location) if location is not None else None
        render_minor = node.render_minor if node else 0
        # 渲染节点只能从 KFD 拓扑取：内核 card 号与 renderD 编号在多卡/虚拟卡机器上会错位
        render_node = f"/dev/dri/renderD{render_minor}" if render_minor > 0 else None

        # hwmon 下是 hwmonN；目录缺失时读原路径自然失败 → 0
        temp_dir = next(iter((dev / "hwmon").glob("hwmon*")), dev / "hwmon")

        # unique_id 是部署按卡收窄的唯一身份（HIP_VISIBLE_DEVICES 的 GPU-<uuid> 取它）：
        # 读不到时整卡不报——拼占位身份等于把一张无法收窄（会抢占同机其它部署的卡）的
        # 卡放进调度池。旧口径是 amd-<槽位> 兜底，随 HIP UUID 注入一并废弃。
        unique_id = _read_text(dev / "unique_id").lower()
        if not unique_id:
            log.warning("AMD card %s 读不到 unique_id（%s），跳过该卡", card_dir.name, slot or "槽位未知")
            return None

        return GpuInfo(
            uuid=unique_id,
            index=index,
            name=_DEVICE_NAMES.get(device_id) or f"AMD GPU {device_id}",
            vendor=self.vendor,
            arch=self.arch,
            soc_model=_decode_gfx(node.gfx_version) if node else None,
            render_node=render_node,
            hip_index=node.hip_index if node else None,
            used_vram_gb=round(used_bytes / _GB, 2),
            total_vram_gb=round(total_bytes / _GB, 2),
            memory_utilization=round(used_bytes / total_bytes * 100, 1),
            utilization=float(_read_int(dev / "gpu_busy_percent")),
            temperature=_read_int(temp_dir / "temp1_input") // _MILLI,  # 毫摄氏度
            power_draw_w=round(_read_int(temp_dir / "power1_average") / _MICRO, 1),  # 微瓦
            driver_version=driver_version,
        )


class _KfdNode(NamedTuple):
    """KFD 拓扑里的一个 GPU 节点（CPU 节点在建表时已过滤掉）。"""

    hip_index: int
    gfx_version: int
    render_minor: int
    domain: int
    location_id: int

    @property
    def location_key(self) -> tuple[int, int]:
        """与 DRM 卡槽位对齐的键：(PCI 域, bus<<8 | devfn)。"""
        return (self.domain, self.location_id)


def _iter_amd_cards() -> Iterator[Path]:
    """按 card 编号排序枚举 AMD 的 DRM 卡片目录。"""
    try:
        cards = [p for p in _DRM_CLASS_DIR.iterdir() if p.name.startswith("card") and p.name[4:].isdigit()]
    except OSError:
        return
    for card_dir in sorted(cards, key=lambda p: int(p.name[4:])):
        if _read_text(card_dir / "device" / "vendor").lower() == _PCI_VENDOR_AMD:
            yield card_dir


def _read_kfd_nodes() -> list[_KfdNode]:
    """读 KFD 拓扑里的 GPU 节点，HIP 序号按节点编号排序后分配。

    先按 ``vendor_id != 0`` 过滤掉 CPU 节点再排序——KFD 的 0 号节点是 CPU，
    直接拿目录名当序号会和运行时看到的序号整体错一位。
    """
    try:
        dirs = sorted((p for p in _KFD_NODES_DIR.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
    except OSError:
        return []

    nodes: list[_KfdNode] = []
    for node_dir in dirs:
        props = _read_kv(node_dir / "properties")
        if not props or _to_int(props.get("vendor_id", "")) == 0:  # 缺属性或 CPU 节点
            continue
        nodes.append(
            _KfdNode(
                len(nodes),
                _to_int(props.get("gfx_target_version", "")),
                _to_int(props.get("drm_render_minor", "")),
                _to_int(props.get("domain", "")),
                _to_int(props.get("location_id", "")),
            )
        )
    return nodes


def _ambiguous_locations(nodes: list[_KfdNode]) -> set[tuple[int, int]]:
    """出现多于一次的 location key（同一 PCI 位置被多个 KFD 节点认领）。

    这些位置无法可靠判断「哪张卡是它」，所以涉及的卡全部不上报。

    哨兵键不参与：``(-1, -1)`` 是槽位解析失败、``(0, 0)`` 是 properties 缺字段的默认值，
    两者与「真的指向同一张卡」无关；把它们算成歧义会让一台拓扑字段不全的机器整批丢卡。
    """
    seen: set[tuple[int, int]] = set()
    ambiguous: set[tuple[int, int]] = set()
    for node in nodes:
        key = node.location_key
        if key in (_INVALID_LOCATION, _MISSING_LOCATION):
            continue
        (ambiguous if key in seen else seen).add(key)
    return ambiguous


def _location_key(slot: str) -> tuple[int, int]:
    """PCI 槽位地址（``0000:07:00.0``）→ (域, bus<<8|devfn)；KFD 的 location_id 同口径。

    解析失败返回 (-1, -1)，与任何 KFD 节点都对不上（虚拟化/命名异常时渲染节点随之留空）。
    """
    try:
        domain_s, bus_s, rest = slot.split(":")
        return (int(domain_s, 16), (int(bus_s, 16) << 8) | ((int(rest[:2], 16) << 3) | int(rest[3:], 16)))
    except (ValueError, IndexError):
        return (-1, -1)


def _decode_gfx(version: int) -> str | None:
    """整型架构版本 → ROCm 惯用的 gfx 串（主版本 + 次版本 + 步进，后两者各一位十六进制）。

    例如 120001 → gfx1201。主版本为零或次版本/步进超过 15（十六进制一位放不下）
    时返回 None——宁可当作「架构未知」也不猜一个标识。
    """
    if version <= 0:
        return None
    major, rest = divmod(version, 10000)
    minor, stepping = divmod(rest, 100)
    if major == 0 or minor > 15 or stepping > 15:
        return None
    return f"gfx{major}{minor:x}{stepping:x}"


def _read_pci_slot(dev: Path) -> str:
    """从 uevent 取 PCI 槽位地址（``0000:07:00.0``）；读不到回退设备目录名。

    PCI 的 uevent 是 ``KEY=VALUE`` 形态（与 KFD 的 ``key value`` 不同），故解析不共用。
    """
    for line in _read_text(dev / "uevent").splitlines():
        if line.startswith("PCI_SLOT_NAME="):
            return line.split("=", 1)[1].strip()
    return dev.resolve().name


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def _read_int(path: Path) -> int:
    return _to_int(_read_text(path))


def _to_int(raw: str) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _read_kv(path: Path) -> dict[str, str]:
    """读 KFD properties 的 ``key value``（空格分隔）格式。

    注意 PCI 的 uevent 是 ``KEY=VALUE``，格式不同，由 :func:`_read_pci_slot` 单独解析。
    """
    out: dict[str, str] = {}
    for line in _read_text(path).splitlines():
        key, _, value = line.partition(" ")
        if key:
            out[key.strip()] = value.strip()
    return out
