"""显存内存一体（统一内存）GPU 判定与占比封顶单测。

覆盖三个面：
- 判定函数：型号整词匹配（GB10 命中、GB100 独显不命中）；
- 采集器回退：NVML 报不出显存（total=0）且是统一内存卡 → 用 /proc/meminfo 补；
  独显查询失败不回退（保留诚实的 0）；
- 预留口径：card_reserve / 账本容量 / feasibility 放行容量按统一内存卡取 0.8。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from llmpod.apps.manager.deployment.resource import (
    UNIFIED_MEMORY_UTILIZATION,
    clamp_vram_utilization,
    vram_utilization_for,
)
from llmpod.utils.hardware import is_unified_memory_gpu


# ---- 判定函数 ----


class TestIsUnifiedMemoryGpu:
    def test_gb10_raw_name(self):
        assert is_unified_memory_gpu("NVIDIA GB10") is True

    def test_gb10_bare_model(self):
        assert is_unified_memory_gpu("GB10") is True

    def test_case_insensitive(self):
        assert is_unified_memory_gpu("nvidia gb10") is True

    def test_gb100_is_discrete(self):
        """GB100 是独显芯片：前缀/片段匹配会误伤它，整词比较必须不命中。"""
        assert is_unified_memory_gpu("NVIDIA GB100") is False

    def test_regular_gpu_not_matched(self):
        assert is_unified_memory_gpu("NVIDIA GeForce RTX 5090") is False
        assert is_unified_memory_gpu("Tesla T4") is False

    def test_empty_and_none(self):
        assert is_unified_memory_gpu("") is False
        assert is_unified_memory_gpu(None) is False


class TestVramUtilizationFor:
    def test_unified_card_gets_08(self):
        assert vram_utilization_for("NVIDIA GB10", 0.9) == UNIFIED_MEMORY_UTILIZATION

    def test_discrete_keeps_default(self):
        assert vram_utilization_for("RTX 5090", 0.9) == 0.9

    def test_none_name_keeps_default(self):
        assert vram_utilization_for(None, 0.9) == 0.9


class TestClampVramUtilization:
    def test_discrete_passthrough(self):
        assert clamp_vram_utilization(0.5, "RTX 5090") == 0.5
        assert clamp_vram_utilization(0.95, "RTX 5090") == 0.95
        assert clamp_vram_utilization(None, "RTX 5090") is None

    def test_unified_caps_high_util(self):
        assert clamp_vram_utilization(0.95, "NVIDIA GB10") == UNIFIED_MEMORY_UTILIZATION

    def test_unified_keeps_low_util(self):
        assert clamp_vram_utilization(0.5, "NVIDIA GB10") == 0.5

    def test_unified_none_gives_default(self):
        """未设占比的统一内存卡取 0.8（不是 None）：None 落进引擎会让 vLLM
        按它自己的默认 0.9 从统一内存池拿走九成。"""
        assert clamp_vram_utilization(None, "NVIDIA GB10") == UNIFIED_MEMORY_UTILIZATION


# ---- 采集器回退 ----


class TestNvidiaUnifiedMemoryFallback:
    def _run_collect(self, monkeypatch, fake_pynvml, meminfo: str | None):
        """驱动 NvidiaCollector.collect 走一遍，返回 GpuInfo 列表。"""
        import sys

        from llmpod.apps.node.collectors.gpu import nvidia as nvidia_mod

        monkeypatch.setitem(sys.modules, "pynvml", fake_pynvml)
        monkeypatch.setattr(nvidia_mod, "pci_vendor_present", lambda vendor: True)

        if meminfo is None:
            monkeypatch.setattr(
                nvidia_mod.Path, "read_text", lambda self: (_ for _ in ()).throw(OSError("no /proc/meminfo"))
            )
        else:
            monkeypatch.setattr(nvidia_mod.Path, "read_text", lambda self: meminfo)

        collector = nvidia_mod.NvidiaCollector()
        return collector.collect()

    def test_unified_card_falls_back_to_host_memory(self, monkeypatch):
        """GB10 上 NVML 显存查询失败（total=0）→ 用 /proc/meminfo 补 total/used。"""
        gpus = self._run_collect(monkeypatch, _FakePynvml(name="NVIDIA GB10"), _MEMINFO_120G)
        assert len(gpus) == 1
        g = gpus[0]
        assert g.total_vram_gb == pytest.approx(120.0, abs=0.01)
        assert g.used_vram_gb == pytest.approx(8.0, abs=0.01)
        # 补出来的利用率也要有值（物理闸用它叠心跳实况）
        assert g.memory_utilization == pytest.approx(8.0 / 120.0 * 100, abs=0.1)

    def test_discrete_card_keeps_zero_on_query_failure(self, monkeypatch):
        """独显 NVML 查失败 → 不回退：把主机内存当显存容量放行是更坏的错误。"""
        gpus = self._run_collect(monkeypatch, _FakePynvml(name="NVIDIA RTX 5090"), _MEMINFO_120G)
        assert gpus[0].total_vram_gb == 0.0
        assert gpus[0].used_vram_gb == 0.0

    def test_unified_card_with_real_vram_untouched(self, monkeypatch):
        """NVML 能报出显存的卡（含未来的统一内存型号驱动升级）→ 原值直通。"""
        gpus = self._run_collect(monkeypatch, _FakePynvml(name="NVIDIA GB10", total_gb=32.0), _MEMINFO_120G)
        assert gpus[0].total_vram_gb == pytest.approx(32.0, abs=0.01)

    def test_meminfo_unreadable_keeps_zero(self, monkeypatch):
        """/proc/meminfo 读不到（非 Linux 路径）→ 统一内存卡也保持 0，不猜。"""
        gpus = self._run_collect(monkeypatch, _FakePynvml(name="NVIDIA GB10"), None)
        assert gpus[0].total_vram_gb == 0.0


_MEMINFO_120G = "\n".join(
    [
        "MemTotal:       125829120 kB",
        "MemFree:         4194304 kB",
        "MemAvailable:   117440512 kB",
        "Buffers:          524288 kB",
        "SwapTotal:             0 kB",
    ]
)


class _FakePynvml:
    """pynvml 替身：一张卡、名字与显存可配；显存查询失败模拟 NVML 不支持。"""

    def __init__(self, name: str, total_gb: float | None = None):
        self._name = name
        self._total_gb = total_gb
        # NVML 函数名空间（collector 用 getattr 式调用 pynvml.nvmlXxx）
        self.nvmlInit = lambda: None
        self.nvmlShutdown = lambda: None
        self.nvmlDeviceGetCount = lambda: 1
        self.nvmlSystemGetDriverVersion = lambda: b"580.12"
        handle = SimpleNamespace(idx=0)
        self.nvmlDeviceGetHandleByIndex = lambda i: handle
        self.nvmlDeviceGetUUID = lambda h: b"GPU-fake-0001"
        self.nvmlDeviceGetName = lambda h: name.encode()

        if total_gb is None:
            # 统一内存 iGPU：NVML 对 memory 查询报不支持
            def unsupported(h):
                raise RuntimeError("NVML_ERROR_NOT_SUPPORTED")

            self.nvmlDeviceGetMemoryInfo = unsupported
        else:

            class _Mem:
                used = 2 * 1024**3
                total = int(total_gb * 1024**3)

            self.nvmlDeviceGetMemoryInfo = lambda h: _Mem()

        class _Util:
            gpu = 7
            memory = 0

        self.nvmlDeviceGetUtilizationRates = lambda h: _Util()
        self.nvmlDeviceGetTemperature = lambda h, t: 45
        self.nvmlDeviceGetFanSpeed = lambda h: 0
        self.nvmlDeviceGetPowerUsage = lambda h: 40000
        self.nvmlDeviceGetPowerManagementLimit = lambda h: 140000
        self.nvmlDeviceGetClockInfo = lambda h, c: 1500
        self.nvmlDeviceGetComputeRunningProcesses = lambda h: []
        self.nvmlDeviceGetPcieThroughput = lambda h, d: 0
        self.nvmlDeviceGetEncoderUtilization = lambda h: (0, 1000000)
        self.nvmlDeviceGetDecoderUtilization = lambda h: (0, 1000000)


# ---- 预留口径 ----


class TestCardReserveUnified:
    def test_default_util_unified_card(self):
        from llmpod.apps.manager.deployment.scheduler.gpu import card_reserve

        g = SimpleNamespace(name="NVIDIA GB10", total_vram_gb=120.0)
        assert card_reserve(g, None) == pytest.approx(120.0 * UNIFIED_MEMORY_UTILIZATION)

    def test_default_util_discrete_card(self):
        from llmpod.apps.manager.deployment.scheduler.gpu import card_reserve

        g = SimpleNamespace(name="NVIDIA RTX 5090", total_vram_gb=32.0)
        assert card_reserve(g, None) == pytest.approx(32.0 * 0.9)

    def test_user_low_util_unified_kept(self):
        from llmpod.apps.manager.deployment.scheduler.gpu import card_reserve

        g = SimpleNamespace(name="NVIDIA GB10", total_vram_gb=120.0)
        assert card_reserve(g, 0.5) == pytest.approx(60.0)

    def test_user_high_util_unified_capped(self):
        from llmpod.apps.manager.deployment.scheduler.gpu import card_reserve

        g = SimpleNamespace(name="NVIDIA GB10", total_vram_gb=120.0)
        assert card_reserve(g, 0.95) == pytest.approx(120.0 * UNIFIED_MEMORY_UTILIZATION)

    def test_user_high_util_discrete_kept(self):
        """独显的显式高占比原样生效（引擎按其 flag 用满，账本按上限记账的语义只对
        统一内存卡收紧——独显用户已拍板显式调高可行）。"""
        from llmpod.apps.manager.deployment.scheduler.gpu import card_reserve

        g = SimpleNamespace(name="NVIDIA RTX 5090", total_vram_gb=32.0)
        assert card_reserve(g, 0.95) == pytest.approx(32.0 * 0.95)


# ---- GB10 全链路（mock NVML 采集 → 调度预留 → 实例 spec → vLLM flag 注入）----


class TestGb10EndToEnd:
    """一台 GB10 节点（NVML 报 NotSupported + /proc/meminfo 120GB）从采集到引擎命令的整链。

    钉住的契约：① 采集把主机内存补进卡显存口径；② 调度预留按 0.8×total 记账；
    ③ 实例 spec 的 vram_percent 是封顶后的值；④ vLLM 适配器注入的
    --gpu-memory-utilization 读同一个值——账本、spec、引擎 flag 三处一个数。
    """

    def _collect_gb10_gpu(self, monkeypatch):
        """驱动 NvidiaCollector 采集一张 GB10（NVML 显存查询不支持，/proc/meminfo 120GB）。"""
        import sys

        from llmpod.apps.node.collectors.gpu import nvidia as nvidia_mod

        fake = _FakePynvml(name="NVIDIA GB10")
        monkeypatch.setitem(sys.modules, "pynvml", fake)
        monkeypatch.setattr(nvidia_mod, "pci_vendor_present", lambda vendor: True)
        monkeypatch.setattr(nvidia_mod.Path, "read_text", lambda self: _MEMINFO_120G)
        gpus = nvidia_mod.NvidiaCollector().collect()
        assert len(gpus) == 1
        return gpus[0]

    async def test_gb10_pipeline_collect_to_engine_flag(self, monkeypatch):
        from llmpod.apps.manager.deployment.engine import get_adapter
        from llmpod.apps.manager.deployment.schemas import Topology
        from llmpod.apps.manager.deployment.scheduler.gpu import GpuScheduler
        from llmpod.apps.manager.deployment.scheduler.topology import expand_standard

        # ① 采集：GB10 显存 = /proc/meminfo 回退值
        g = self._collect_gb10_gpu(monkeypatch)
        assert g.total_vram_gb == pytest.approx(120.0, abs=0.01)
        assert g.used_vram_gb == pytest.approx(8.0, abs=0.01)

        # ② 调度：采集产物投影成候选卡，未设占比 → 预留 0.8×120=96GB
        from llmpod.apps.manager.deployment.schemas import GpuCandidate

        cand = GpuCandidate(
            uuid=g.uuid,
            node_id="node-gb10",
            index=g.index,
            arch=g.arch,
            total_vram_gb=g.total_vram_gb,
            status="online",
            name=g.name,
            used_vram_gb=g.used_vram_gb,
        )
        ledger = _E2ELedger()
        sched = GpuScheduler(ledger)
        instances = expand_standard(Topology(tp=1, replicas=1))
        assignments = await sched.assign(
            "dep-gb10",
            instances,
            [cand],
            vram_per_gpu_gb=70.0,  # 70GB 模型：96GB 预留装得下（0.9×120=108 也装得下，
            # 但钉的是统一内存口径本身）
            arch="nvidia",
        )
        a = assignments[0]
        assert a.allocated["GPU-fake-0001"] == pytest.approx(120.0 * UNIFIED_MEMORY_UTILIZATION)
        # assign 把封顶值盖进实例 spec（引擎 flag 注入读的就是它）
        assert instances[0].vram_percent == UNIFIED_MEMORY_UTILIZATION
        # assignment 行的持久化口径同值
        assert a.gpu_memory_utilization == UNIFIED_MEMORY_UTILIZATION

        # ③ 引擎：vLLM 适配器注入 --gpu-memory-utilization 读 spec 的封顶值
        adapter = get_adapter("vllm")
        instances[0].gpu_arch = "nvidia"
        args = adapter.generate_start_args(instances[0], Topology(tp=1, replicas=1), {})
        assert "--gpu-memory-utilization" in args
        idx = args.index("--gpu-memory-utilization")
        assert float(args[idx + 1]) == pytest.approx(UNIFIED_MEMORY_UTILIZATION)

    async def test_gb10_ledger_envelope_is_08(self, monkeypatch):
        """账本容量信封按 0.8：两份 0.7×total 的显式占比（各 84GB）叠在同一张
        120GB GB10 上，第二份必须被拒（84×2=168 > 96）；同场景在独显 108GB 信封下
        同样拒，钉的点是统一内存卡不会因为「显存=主机内存」而放宽信封。"""
        from llmpod.apps.manager.deployment.schemas import GpuCandidate, Topology
        from llmpod.apps.manager.deployment.scheduler.gpu import GpuScheduler
        from llmpod.apps.manager.deployment.scheduler.topology import expand_standard

        cand = GpuCandidate(
            uuid="GPU-fake-0001",
            node_id="node-gb10",
            index=0,
            arch="nvidia",
            total_vram_gb=120.0,
            status="online",
            name="NVIDIA GB10",
            used_vram_gb=8.0,
        )
        ledger = _E2ELedger()
        sched = GpuScheduler(ledger)
        insts = expand_standard(Topology(tp=1, replicas=1))
        ok = await sched.assign("dep-a", insts, [cand], vram_per_gpu_gb=60.0, arch="nvidia", vram_percent=0.7)
        assert ok
        from llmpod.core.exceptions import LLMPodValidationError

        with pytest.raises(LLMPodValidationError):
            await sched.assign(
                "dep-b",
                expand_standard(Topology(tp=1, replicas=1)),
                [cand],
                vram_per_gpu_gb=60.0,
                arch="nvidia",
                vram_percent=0.7,
            )


    def test_gb10_feasibility_cap_differs_from_discrete(self):
        """可部署性判定：同样 120GB 卡，100GB 模型在独显（0.9→108GB）判可部署，
        在 GB10（0.8→96GB）判装不下——统一内存卡的放行容量必须收 0.8，否则
        「预检绿灯、创建必败」。"""
        from llmpod.apps.manager.deployment.feasibility import GPUResource, _assess_groups

        gb10 = GPUResource(
            cluster_id=1, cluster_name="c1", arch="nvidia",
            total_vram_gb=120.0, name="NVIDIA GB10", used_vram_gb=0.0,
        )
        groups = _assess_groups([gb10], required_gb=100.0)
        assert groups[0].can_fit is False  # 100 > 120×0.8=96

        discrete = GPUResource(
            cluster_id=2, cluster_name="c2", arch="nvidia",
            total_vram_gb=120.0, name="NVIDIA B200", used_vram_gb=0.0,
        )
        groups = _assess_groups([discrete], required_gb=100.0)
        assert groups[0].can_fit is True  # 100 ≤ 120×0.9=108


class _E2ELedger:
    """端到端用账本镜像：容量按传入 util（统一内存卡 0.8）折算。"""

    def __init__(self):
        self.reserved: dict[str, dict[str, float]] = {}

    def _used(self, uuid):
        return sum(r.get(uuid, 0.0) for r in self.reserved.values())

    def get_available(self, uuid, total, util=0.9):
        return max(0.0, total * util - self._used(uuid))

    async def reserve(self, deployment_id, uuid, vram_gb, total_gb, util=0.9):
        if self._used(uuid) + vram_gb > total_gb * util + 1e-9:
            return False
        self.reserved.setdefault(deployment_id, {})[uuid] = vram_gb
        return True

    async def force_reserve(self, deployment_id, uuid, vram_gb):
        self.reserved.setdefault(deployment_id, {})[uuid] = vram_gb

    async def release_cards(self, deployment_id, gpu_uuids):
        gpus = self.reserved.get(deployment_id)
        if gpus:
            for u in gpu_uuids:
                gpus.pop(u, None)

    async def release(self, deployment_id):
        self.reserved.pop(deployment_id, None)
