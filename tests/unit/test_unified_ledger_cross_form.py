"""统一内存跨形态账本扣减单测。

GB10 一类显存内存一体的节点上，显存预留与内存预留花的是**同一块物理 DRAM**：
本组测试钉 ``ResourceLedger`` 的跨形态扣减——reserve（显存维）把同节点内存预留计入
本卡容量校验，reserve_ram（内存维）把同节点统一卡显存预留计入节点容量校验，
get_available* 对称扣减。独显节点（不在登记表）两维独立，行为与旧口径完全一致。
"""

from __future__ import annotations

import pytest
from types import SimpleNamespace

from llmpod.apps.manager.deployment.resource_ledger import ResourceLedger


def _ledger_with_gb10(card_uuid: str = "GPU-GB10", node_id: str = "n1") -> ResourceLedger:
    """真 ledger + 手工登记一张 GB10（绕开 DB：登记表查询路径不在此测，算术口径在此钉）。"""
    ledger = ResourceLedger()
    ledger._unified_cards = {card_uuid: node_id}
    return ledger


async def test_gpu_reserve_counts_ram_share():
    """GPU 预留时计入同节点已预留的内存：80GB 卡（0.9=72 信封）先 RAM 预留 60GB，
    GPU 再要 30GB → 60+30=90 > 72 必须被拒（旧口径会放行 → 跨形态超卖）。"""
    ledger = _ledger_with_gb10()
    assert await ledger.reserve_ram("dep-cpu", "n1", 60.0, 128.0) is True
    assert await ledger.reserve("dep-gpu", "GPU-GB10", 30.0, 80.0) is False


async def test_ram_reserve_counts_vram_share():
    """RAM 预留时计入同节点统一卡已预留的显存：反向对称。"""
    ledger = _ledger_with_gb10()
    assert await ledger.reserve("dep-gpu", "GPU-GB10", 60.0, 80.0) is True  # 60 ≤ 72
    assert await ledger.reserve_ram("dep-cpu", "n1", 60.0, 128.0) is False  # 60+60 > 115.2


async def test_fits_when_share_small():
    """跨形态扣减只是合并预算，不是收紧：份额装得下照常放行。"""
    ledger = _ledger_with_gb10()
    assert await ledger.reserve("dep-gpu", "GPU-GB10", 60.0, 80.0) is True
    assert await ledger.reserve_ram("dep-cpu", "n1", 50.0, 128.0) is True  # 60+50 ≤ 115.2


async def test_release_restores_capacity():
    """release 后跨形态扣减份额消失，另一维恢复可用。"""
    ledger = _ledger_with_gb10()
    assert await ledger.reserve("dep-gpu", "GPU-GB10", 60.0, 80.0) is True
    await ledger.release("dep-gpu")
    assert await ledger.reserve_ram("dep-cpu", "n1", 110.0, 128.0) is True  # 110 ≤ 115.2


async def test_force_paths_bypass_cross_check():
    """force 语义不变：超额用户自担，两维 force 都直接记账；读侧如实反映两维之和。"""
    ledger = _ledger_with_gb10()
    await ledger.force_reserve("dep-gpu", "GPU-GB10", 60.0)
    await ledger.force_reserve_ram("dep-cpu", "n1", 80.0)
    assert ledger.get_available("GPU-GB10", 80.0) == 0.0  # 60+80 > 72，钳 0


async def test_get_available_ram_deducts_vram():
    """读侧对称：节点可用内存扣掉统一卡显存预留。"""
    ledger = _ledger_with_gb10()
    assert await ledger.reserve("dep-gpu", "GPU-GB10", 60.0, 80.0) is True
    assert ledger.get_available_ram("n1", 128.0) == pytest.approx(115.2 - 60.0)


async def test_get_available_deducts_ram():
    """读侧对称：卡可用显存扣掉同节点内存预留。"""
    ledger = _ledger_with_gb10()
    assert await ledger.reserve_ram("dep-cpu", "n1", 50.0, 128.0) is True
    assert ledger.get_available("GPU-GB10", 80.0) == pytest.approx(72.0 - 50.0)


async def test_discrete_card_unaffected():
    """独显卡（不在登记表）两维独立：跨形态扣减不生效，旧口径完全保留。"""
    ledger = ResourceLedger()  # 登记表空
    assert await ledger.reserve_ram("dep-cpu", "n1", 60.0, 128.0) is True
    assert await ledger.reserve("dep-gpu", "GPU-4090", 30.0, 80.0) is True  # 无 RAM 份额
    assert ledger.get_available("GPU-4090", 80.0) == pytest.approx(72.0 - 30.0)
    assert ledger.get_available_ram("n1", 128.0) == pytest.approx(115.2 - 60.0)


async def test_unified_vram_on_sums_only_registered_node():
    """节点份额只累计登记到**本节点**的统一卡：多节点不串账。"""
    ledger = ResourceLedger()
    ledger._unified_cards = {"GPU-A": "n1", "GPU-B": "n2"}
    await ledger.reserve("dep-1", "GPU-A", 40.0, 80.0)
    await ledger.reserve("dep-2", "GPU-B", 30.0, 80.0)
    assert ledger.get_available_ram("n1", 128.0) == pytest.approx(115.2 - 40.0)
    assert ledger.get_available_ram("n2", 128.0) == pytest.approx(115.2 - 30.0)


class _FakeSession:
    """refresh_unified_cards 查询路径的会话桩：execute(select(Gpu)) 返回可控行集。

    调用形态：``(await session.execute(stmt)).scalars()`` 直接迭代出行对象。
    """

    def __init__(self, rows):
        self._rows = rows

    async def execute(self, stmt):
        return SimpleNamespace(scalars=lambda: list(self._rows))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _gpu_row(uuid, node_id, name, status="online"):

    return SimpleNamespace(uuid=uuid, node_id=node_id, name=name, status=status)


class TestRefreshUnifiedCards:
    async def test_loads_registered_cards_by_name(self):
        """查询路径：名字命中的卡按 uuid→node_id 落登记表；独显不进。"""
        ledger = ResourceLedger()
        n = await ledger.refresh_unified_cards(
            _FakeSession([
                _gpu_row("GPU-A", "n1", "NVIDIA GB10"),
                _gpu_row("GPU-B", "n2", "RTX 4090"),
            ])
        )
        assert n == 1
        assert ledger._unified_cards == {"GPU-A": "n1"}

    async def test_offline_cards_not_registered(self):
        """离线卡不登记：登记表只认在线行，离线/已删卡不再扣节点内存可用量。"""
        ledger = ResourceLedger()
        await ledger.refresh_unified_cards(
            _FakeSession([
                _gpu_row("GPU-A", "n1", "NVIDIA GB10", status="offline"),
                _gpu_row("GPU-B", "n2", "NVIDIA GB10"),
            ])
        )
        assert ledger._unified_cards == {"GPU-B": "n2"}

    async def test_query_failure_keeps_old_table(self):
        """查询抛错保留旧登记表（消融盲区钉子：互扣失效方向偏安全）。"""

        class _Boom:
            async def execute(self, stmt):
                raise RuntimeError("db down")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        ledger = ResourceLedger()
        ledger._unified_cards = {"GPU-OLD": "n1"}
        n = await ledger.refresh_unified_cards(_Boom())
        assert n == 1
        assert ledger._unified_cards == {"GPU-OLD": "n1"}


async def test_scale_out_refreshes_registry_before_assign():
    """扩容路径含统一卡登记表刷新（消融盲区钉子：登记表滞后时按两池独立放行）。

    扩容主流程深（拓扑/存量行装配，需 DB 与模型行），行为级驱动不现实——这里钉
    模块内 refresh 调用**位于 assign 调用之前**：删掉 scale.py 的 refresh 行或把它
    挪到 assign 之后，源序断言即红（变异即消融）。
    """
    import llmpod.apps.manager.deployment.scale as scale_mod
    from pathlib import Path

    src = Path(scale_mod.__file__).read_text()
    refresh_pos = src.find("refresh_unified_cards")
    assert refresh_pos != -1, "扩容路径缺 refresh_unified_cards 调用"
    assign_pos = src.find("GpuScheduler(orch.ledger).assign")
    assert assign_pos != -1
    assert refresh_pos < assign_pos, "登记表刷新须在扩容 assign 之前"
