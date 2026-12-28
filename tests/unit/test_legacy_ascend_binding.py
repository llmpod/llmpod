"""旧 Docker 昇腾实例按实际设备号与当前芯片身份核对。"""

import pytest

from llmpod.apps.manager.deployment.ascend_compat import legacy_pool, resolve_legacy_devices
from llmpod.apps.manager.deployment.schemas import GpuCandidate, InstanceSpec
from llmpod.core.exceptions import Conflict


def _card(uuid, physical, *, index=0, node="n", arch="cann", status="online"):
    return GpuCandidate(
        uuid=uuid, node_id=node, arch=arch, index=index, ascend_phy_id=physical, total_vram_gb=32, status=status
    )


def _instance(boards, devices, **kwargs):
    return InstanceSpec(
        legacy_ascend=True,
        gpu_arch="cann",
        assigned_node="n",
        assigned_gpu_uuids=boards,
        assigned_gpus=devices,
        **kwargs,
    )


def test_legacy_node_still_requires_same_index_and_board():
    inst = _instance(["board"], [1])
    assert resolve_legacy_devices(inst, [_card("board", None, index=1)]) == ["board"]
    with pytest.raises(Conflict):
        resolve_legacy_devices(inst, [_card("board", None), _card("replacement", None, index=1)])


def test_rollback_uses_original_boards_but_keeps_the_verified_chip_for_next_upgrade():
    inst = _instance(["B"], [1], ascend_chip_uuids=["A-chip1"])
    old = [_card("A", None), _card("B", None, index=1)]
    assert resolve_legacy_devices(inst, old) == ["B"]
    assert inst.ascend_chip_uuids == ["A-chip1"]
    assert resolve_legacy_devices(inst, [_card("A-chip1", 1)]) == ["A-chip1"]
    with pytest.raises(Conflict):
        resolve_legacy_devices(inst, [_card("A", None, index=1), _card("B", None)])
    expanded = _instance(["A-chip1"], [1], ascend_chip_uuids=["A-chip1"])
    with pytest.raises(Conflict):
        resolve_legacy_devices(expanded, old)


def test_legacy_mounts_retain_physical_order_even_when_chip_indices_change():
    cards = [
        _card("B", 5),
        _card("A-chip1", 9, index=1),
        _card("A-chip0", 8, index=2),
        _card("different-node", 9, node="other"),
        _card("NVIDIA", None, index=9, arch="nvidia"),
    ]
    inst = _instance(["A", "B"], [9, 5])
    before = inst.model_dump()
    assert resolve_legacy_devices(inst, cards) == ["A-chip1", "B"]
    assert inst.model_dump() == before


@pytest.mark.parametrize("chips", [[], ["A-chip0"], ["A-chip0", ""], ["A-chip0", "A-chip0"]])
def test_rollback_rejects_corrupt_saved_binding(chips):
    inst = _instance(["A", "B"], [0, 1], ascend_chip_uuids=chips)
    with pytest.raises(Conflict, match="记录"):
        resolve_legacy_devices(inst, [_card("A", None), _card("B", None, index=1)])


@pytest.mark.parametrize("uuid", ["ascend-3-Ascend910_9362-chip1", "ascend-3-910B4", "ascend-3-Ascend910C"])
def test_serial_unavailable_allows_more_precise_same_card_910_name(uuid):
    inst = _instance(["ascend-3-Ascend910"], [4])
    assert resolve_legacy_devices(inst, [_card(uuid, 4)]) == [uuid]


@pytest.mark.parametrize("uuid", ["ascend-4-Ascend910_9362-chip1", "ascend-3-310P3", "ascend-3-910X", "other-chip0"])
def test_serial_unavailable_rejects_card_or_family_change(uuid):
    with pytest.raises(Conflict):
        resolve_legacy_devices(_instance(["ascend-3-Ascend910"], [4]), [_card(uuid, 4)])


def test_original_board_ordinal_used_a_chip_on_another_board():
    # 旧板 B 的序号 1 进入了容器设备列表，实际占用 A 上的 /dev/davinci1。
    cards = [_card("A-chip0", 0), _card("A-chip1", 1, index=1), _card("B-chip1", 3, index=2)]
    inst = _instance(["B"], [1])
    previous = {0: "A", 1: "B"}
    assert resolve_legacy_devices(inst, cards, previous_boards=previous) == ["A-chip1"]
    for incomplete in (None, {1: "B"}, {0: "A", 1: "B", 2: "C"}, {0: "B", 1: "A"}):
        with pytest.raises(Conflict):
            resolve_legacy_devices(inst, cards, previous_boards=incomplete)
    with pytest.raises(Conflict):
        resolve_legacy_devices(inst, cards[:2] + [_card("C", 3)], previous_boards=previous)
    with pytest.raises(Conflict):
        resolve_legacy_devices(inst, [_card("B", 0), _card("A", 1)], previous_boards=previous)

    inst.ascend_chip_uuids = ["A-chip1"]
    assert resolve_legacy_devices(inst, cards) == ["A-chip1"]
    swapped = [_card("A-chip0", 1), _card("A-chip1", 0, index=1), cards[2]]
    with pytest.raises(Conflict):
        resolve_legacy_devices(inst, swapped, previous_boards=previous)


@pytest.mark.parametrize(
    "cards",
    [
        [],
        [_card("A", 0, node="other")],
        [_card("A", 0, arch="nvidia")],
        [_card("A", 0, status="offline")],
        [_card("A", 8)],
        [_card("B-chip0", 0)],
        [_card("A-chip0", 0), _card("A-chip1", 0)],
        [_card("A-chip0", 0), _card("A-chip0", 1)],
        [_card("A", 0), _card("A-chip0", 1)],
        [_card("A-chip0", 0), _card("B", None, index=1)],
    ],
)
def test_no_device_or_ambiguous_reporting_never_guesses(cards):
    with pytest.raises(Conflict):
        resolve_legacy_devices(_instance(["A"], [0]), cards)


@pytest.mark.parametrize(
    ("boards", "devices"),
    [([], []), (["A"], []), ([""], [0]), (["A", "B"], [0, 0]), (["A", "A"], [0, 1]), (["A"], [-1])],
)
def test_invalid_legacy_assignment_is_rejected(boards, devices):
    with pytest.raises(Conflict):
        resolve_legacy_devices(_instance(boards, devices), [_card("A", 0), _card("B", 1)])


def test_previous_container_configuration_conflict_blocks_only_recreation():
    with pytest.raises(Conflict, match="原容器"):
        resolve_legacy_devices(_instance(["A"], [0], legacy_ascend_conflict=True), [_card("A", 0)])


def test_scale_preserves_device_ids_and_excludes_whole_occupied_board():
    nvidia = _card("NV", None, index=2, arch="nvidia")
    cards = [
        _card("A-chip1", 8, index=1),
        _card("A-chip0", 9),
        _card("B-chip0", 2, index=2),
        _card("B-chip1", 3, index=3),
        _card("C", 12, index=4),
        _card("old", None, node="old-node", index=5),
        nvidia,
    ]
    pool = legacy_pool(cards, occupied_uuids={"B-chip1"})
    assert [(c.uuid, c.index) for c in pool] == [("A-chip1", 8), ("C", 12), ("old", 5), ("NV", 2)]
    assert pool[0].total_vram_gb == 32 and cards[0].index == 1
    assert pool[-1] is nvidia
    assert [c.uuid for c in legacy_pool(cards, occupied_uuids={"A", "B"})] == ["C", "old", "NV"]


def test_scale_excludes_ambiguous_node_only():
    cards = [_card("A", 0), _card("B", 0), _card("C", 0, node="other"), _card("D", 1, status="stale")]
    pool = legacy_pool(cards)
    assert [c.uuid for c in pool] == ["C"]
