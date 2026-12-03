"""统一内存求解口径单测。

钉 ``estimate_memory_requirements`` 的 ``unified`` 分支与 ``lane_candidates`` 的
统一内存装配——GB10 一类显存内存同块的节点上：

- 「有层数上卡」的档位按 显存+内存 两份之和对照显存信封（旧口径会把物理上装不下
  的中间档标成「可行」，统一口径不再）；
- 两端解（纯 CPU / 全量上卡）不受 ``unified`` 影响（自动取解行为不漂移）；
- 约束①按单池判（效果被两端取解语义吸收，只影响中间档标记，见用例注释）；
- lane_candidates 给统一内存节点置位 ``unified``，内存池叠加心跳实况闸。

测算用的固定输入：权重 60GB、KV 5GB、8 层，显存可用 50（信封 45）/ 内存可用 100
（信封 90）。上卡档的物理总占用 = 显存 + 内存 = 权重 + KV = 65GB（与层数无关）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from llmpod.apps.manager.deployment.resource import (
    estimate_memory_requirements,
    lane_candidates,
)


def _estimate(unified: bool):
    return estimate_memory_requirements(
        weight_gb=60.0,
        kv_gb=5.0,
        total_layers=8,
        vram_avail_gb=50.0,
        ram_avail_gb=100.0,
        unified=unified,
        headroom=0.9,
        allow_cpu=True,
    )


class TestUnifiedTierSemantics:
    def test_phantom_middle_tier_killed(self):
        """5 层档（vram 42.5 ≤ 45 且 ram 22.5 ≤ 90）：独显两池各自装得下判可行；
        统一内存两份都从同一块 DRAM 出，42.5+22.5=65 > 45 显存信封 → 不可行。"""
        est_d = _estimate(unified=False)
        est_u = _estimate(unified=True)
        assert est_d is not None and est_u is not None
        assert est_d.tiers[5].feasible is True  # 独显：两池各自装得下即标可行（物理上同块装不下）
        assert est_u.tiers[5].feasible is False  # 统一内存：被杀

    def test_full_gpu_endpoint_identical(self):
        """全量上卡档（vram 65、ram 0）：65 > 45——两口径同判不可行（两端解不漂移）。"""
        est_d = _estimate(unified=False)
        est_u = _estimate(unified=True)
        assert est_d.tiers[-1].feasible is False
        assert est_u.tiers[-1].feasible is False

    def test_pure_cpu_endpoint_identical_and_feasible(self):
        """纯 CPU 档（ram 65 ≤ 90）：两口径同判可行，且取解落 CPU 档——统一内存的
        0.8 哲学只管辖上卡档，CPU 档维持内存信封（大模型退路的容量优势不丢）。"""
        est_d = _estimate(unified=False)
        est_u = _estimate(unified=True)
        assert est_d.tiers[0].feasible is True
        assert est_u.tiers[0].feasible is True
        assert est_u.scenario == "cpu_only"
        assert est_u.recommended_tier == 0

    def test_total_constraint_effect_absorbed_by_two_endpoint_solve(self):
        """约束①单池化的效果被「只在两端取解」吸收：能放行的部署（某端可行）必然
        W+KV ≤ 该端信封 ≤ 单池；两端都不行的场景两口径都返回 None。此用例钉
        「统一内存不会因约束①而误拒两端可行的部署」——与独显同返回 CPU 解。"""
        assert _estimate(unified=True) is not None
        assert _estimate(unified=False) is not None


class TestOffloadAssessmentMatchesScheduling:
    """feasibility 的逐层 offload 判定须与调度的预留口径一致（vram_headroom 传卡占比）。

    95GB 模型 + 120GB GB10：显存信封取卡口径 0.8（=card_reserve 的 96GB）时全量
    上卡档必不可行；不传 vram_headroom 沿用通用 0.9（108GB）会给出「预检放行、
    调度必拒」的矛盾结论——此组测试钉死这条对齐。
    """

    def test_gb10_full_gpu_tier_uses_card_envelope(self):
        from llmpod.apps.manager.deployment.resource import estimate_memory_requirements

        est = estimate_memory_requirements(
            weight_gb=95.0, kv_gb=5.0, total_layers=80,
            vram_avail_gb=120.0, ram_avail_gb=120.0,
            unified=True, allow_cpu=True, vram_headroom=0.8,
        )
        assert est is not None
        assert est.tiers[-1].feasible is False  # 100 > 96：与 card_reserve 同口径
        assert est.tiers[0].feasible is True  # 100 ≤ 0.9×120=108：CPU 档照常
        assert est.scenario == "cpu_only"

    def test_assess_offload_passes_card_envelope(self):
        """_assess_offload_nodes 把 NodeResource.vram_util 传给求解（regression：曾经
        漏传导致 GB10 预检按 0.9 放行）。"""
        from llmpod.apps.manager.deployment.feasibility import NodeResource, _assess_offload_nodes

        node = NodeResource(
            cluster_id=1, cluster_name="c", node_id="n-gb10", hostname="gb10",
            nvidia_gpus=1, avail_vram_gb=120.0, max_card_vram_gb=120.0,
            avail_ram_gb=120.0, memory_gb=120.0,
            realtime_vram=True, realtime_ram=True,
            vram_util=0.8, unified=True,
        )
        out = _assess_offload_nodes([node], 95.0, total_layers=80, weight_gb=95.0, kv_gb=5.0, allow_cpu_lane=True)
        assert out[0].fit_full_gpu is False  # 与调度一致：全量上卡按 0.8 拒
        assert out[0].fit_offload is True  # CPU 档可行 → 可部署（走 CPU 形态）
        assert out[0].unified is True
        assert out[0].combined_gb == pytest.approx(120.0)  # max(120,120)，不是 240


class _Ledger:
    """账本桩：显存 get_available / 内存 get_available_ram 都给固定可用量。"""

    def __init__(self, vram_avail=100.0, ram_avail=100.0):
        self._vram, self._ram = vram_avail, ram_avail

    def get_available(self, uuid, total, util=0.9):
        return self._vram

    def get_available_ram(self, node_id, total, util=0.9):
        return self._ram


class TestLaneCandidatesUnified:
    def test_unified_flag_from_card_name(self):
        """节点上有 GB10 卡（名字命中）→ LaneCandidate.unified=True；独显卡节点 False。"""
        gb10 = SimpleNamespace(
            uuid="g1", node_id="n1", arch="nvidia", name="NVIDIA GB10", total_vram_gb=100.0, used_vram_gb=0.0
        )
        dgpu = SimpleNamespace(
            uuid="g2", node_id="n2", arch="nvidia", name="RTX 4090", total_vram_gb=24.0, used_vram_gb=0.0
        )
        nodes = [SimpleNamespace(node_id="n1", memory_gb=100.0), SimpleNamespace(node_id="n2", memory_gb=64.0)]
        out = {c.node_id: c for c in lane_candidates(nodes, [gb10, dgpu], _Ledger())}
        assert out["n1"].unified is True
        assert out["n2"].unified is False

    def test_ram_physical_gate(self):
        """内存池叠加心跳实况闸：账本说 100 可用、心跳已用 60（总量 100）→ 池 40。"""
        node = SimpleNamespace(node_id="n1", memory_gb=100.0, ram_used_gb=60.0)
        out = lane_candidates([node], [], _Ledger(ram_avail=100.0))
        assert out[0].ram_avail_gb == pytest.approx(40.0)

    def test_ram_gate_skipped_without_heartbeat(self):
        """节点未上报已用（ram_used_gb 缺失）→ 维持纯账本口径（乐观，与显存侧同语义）。"""
        node = SimpleNamespace(node_id="n1", memory_gb=100.0)
        out = lane_candidates([node], [], _Ledger(ram_avail=100.0))
        assert out[0].ram_avail_gb == pytest.approx(100.0)

    def test_ram_gate_takes_min_with_ledger(self):
        """双闸取严：账本 30 < 物理剩余 40 时取账本 30（账本看得见已规划未起）。"""
        node = SimpleNamespace(node_id="n1", memory_gb=100.0, ram_used_gb=60.0)
        out = lane_candidates([node], [], _Ledger(ram_avail=30.0))
        assert out[0].ram_avail_gb == pytest.approx(30.0)
