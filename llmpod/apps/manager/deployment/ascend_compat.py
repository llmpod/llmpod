"""保留旧版 Docker 昇腾部署的设备顺序，用当前芯片 UUID 做占用核算。"""

import re
from collections import defaultdict

from llmpod.apps.manager.deployment.schemas import GpuCandidate, InstanceSpec
from llmpod.config.constants import GpuStatus
from llmpod.core.exceptions import Conflict


def board_uuid(uuid: str) -> str:
    """多芯片采集器仅在板卡标识末尾追加 -chipN。"""
    return re.sub(r"-chip[0-9]+$", "", uuid)


def _same_board(old: str, current: str) -> bool:
    if old == current:
        return True
    # 没有电子标签时，两代采集器均使用 ascend-{card_id}-{name}。
    # 新驱动可把通用 Ascend910 细化为具体型号，不能放宽到任意同序号板卡。
    fallback = re.fullmatch(r"(ascend-[0-9]+-)Ascend910", old)
    if not fallback or not current.startswith(fallback[1]):
        return False
    model = current.removeprefix(fallback[1])
    return re.fullmatch(r"(?:Ascend)?910(?:_[0-9]+|[ABC][0-9]*)|A3", model) is not None


def _devices(cards: list[GpuCandidate]) -> dict[int, GpuCandidate]:
    """只接收同一节点的一代采集结果。旧节点必须同时验证原序号和板 UUID。"""
    if not cards:
        raise Conflict("原节点没有在线的昇腾设备")
    physical = cards[0].ascend_phy_id is not None
    by_device = {}
    uuids = set()
    for card in cards:
        if (card.ascend_phy_id is not None) != physical:
            raise Conflict("昇腾设备物理编号上报不完整，请核查节点")
        device = card.ascend_phy_id if card.ascend_phy_id is not None else card.index
        if device < 0 or device in by_device or not card.uuid or card.uuid in uuids:
            raise Conflict("昇腾设备编号或 UUID 缺失、重复，请核查节点")
        by_device[device] = card
        uuids.add(card.uuid)
    if physical:
        for uuid in uuids:
            board = board_uuid(uuid)
            if not board or (board != uuid and board in uuids):
                raise Conflict("昇腾板卡与芯片 UUID 上报冲突，请核查节点")
    return by_device


def _unchanged_boards(previous: dict[int, str], cards: list[GpuCandidate]) -> bool:
    # 旧版按板排序，却用板序号直接挂 /dev/davinciN。多芯片机器上 N
    # 可能实际指向另一块板。只有完整的旧清单与新清单一一对应才接受这种绑定。
    current = {board_uuid(card.uuid) for card in cards}
    if len(current) != len(previous) or len(current) == len(cards):
        return False
    for old in previous.values():
        matches = [uuid for uuid in current if _same_board(old, uuid)]
        if len(matches) != 1:
            return False
        current.remove(matches[0])
    return True


def resolve_legacy_devices(
    inst: InstanceSpec,
    pool: list[GpuCandidate],
    *,
    previous_boards: dict[int, str] | None = None,
) -> list[str]:
    """按旧容器的实际挂载顺序核对设备。不能用新展示序号或任意第一颗芯片替代。"""
    if inst.legacy_ascend_conflict:
        raise Conflict("昇腾实例上次启动时的设备与原分配不一致，请核查原容器挂载")
    devices = inst.assigned_gpus or []
    boards = inst.assigned_gpu_uuids or []
    if not inst.assigned_node or not devices or len(devices) != len(boards) or not all(boards):
        raise Conflict("昇腾实例缺少完整的原节点、设备编号或 UUID")
    if len(set(devices)) != len(devices) or len(set(boards)) != len(boards):
        raise Conflict("昇腾实例原设备编号或 UUID 重复")
    verified = inst.ascend_chip_uuids
    if verified is not None and (
        len(verified) != len(devices) or len(set(verified)) != len(verified) or not all(verified)
    ):
        raise Conflict("已核实的昇腾芯片 UUID 记录不完整或重复")
    cards = [
        card
        for card in pool
        if card.node_id == inst.assigned_node and card.arch == "cann" and card.status == GpuStatus.ONLINE
    ]
    by_device = _devices(cards)
    missing = [number for number in devices if number not in by_device]
    if missing:
        raise Conflict(f"节点 {inst.assigned_node} 的原昇腾设备不可用，请核查物理编号 {missing}")
    selected = [by_device[number] for number in devices]
    actual = [card.uuid for card in selected]
    if selected[0].ascend_phy_id is None:
        # 节点回滚后恢复按板上报。仍要核对原序号和整板 UUID；
        # 已核实的芯片 UUID 留在实例上，节点再次升级时继续校验。
        if actual != boards:
            raise Conflict("原昇腾板卡序号与 UUID 不符，请核查节点")
        return actual
    if verified is not None:
        if actual != verified:
            raise Conflict("原昇腾设备的物理编号与已核实的芯片 UUID 不符，请核查节点")
        return actual
    for old, chip in zip(boards, actual):
        if old != chip and not _same_board(old, board_uuid(chip)):
            break
    else:
        return actual
    if previous_boards and _unchanged_boards(previous_boards, cards):
        previous = [previous_boards.get(n) for n in devices]
        if previous == boards:
            return actual
    raise Conflict("原昇腾设备物理编号与板卡 UUID 不符，请核查节点")


def legacy_pool(pool: list[GpuCandidate], *, occupied_uuids: set[str] | None = None) -> list[GpuCandidate]:
    """旧部署扩容时每板最多一份；不改变芯片 UUID 和容量，按物理号生成挂载。"""
    by_node = defaultdict(list)
    for card in pool:
        if card.arch == "cann" and card.status == GpuStatus.ONLINE:
            by_node[card.node_id].append(card)
    occupied = {board_uuid(uuid) for uuid in occupied_uuids or ()}
    candidates = {}
    for cards in by_node.values():
        try:
            devices = _devices(cards)
        except Conflict:
            # 有歧义的节点不可扩容，其他节点仍可参与。
            continue
        seen = set()
        for number, card in sorted(devices.items()):
            board = board_uuid(card.uuid)
            if board in seen or any(_same_board(old, board) for old in occupied):
                continue
            seen.add(board)
            candidates[card.node_id, card.uuid] = card.model_copy(update={"index": number})
    result = []
    for card in pool:
        if card.arch != "cann":
            result.append(card)
        elif card.status == GpuStatus.ONLINE:
            candidate = candidates.get((card.node_id, card.uuid))
            if candidate is not None:
                result.append(candidate)
    return result
