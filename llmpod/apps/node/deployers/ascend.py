"""启动前核对昇腾分配，避免监控采样与启动之间的设备变化导致串卡。"""

import json

from llmpod.apps.node.collectors.gpu.ascend import AscendCollector
from llmpod.apps.node.exceptions import TaskExecutionError
from llmpod.config.ascend import ascend_devices
from llmpod.tunnel.schemas import DeploySpec
from llmpod.utils.docker_naming import LABEL_ASCEND_UUIDS


def assigned_uuids(spec: DeploySpec) -> list[str] | None:
    raw = (spec.labels or {}).get(LABEL_ASCEND_UUIDS)
    if raw is None:
        return None  # 旧管理端没有下发 UUID
    try:
        uuids = json.loads(raw)
    except ValueError as exc:
        raise TaskExecutionError("昇腾设备 UUID 列表无法解析") from exc
    if (
        not isinstance(uuids, list)
        or not uuids
        or not all(isinstance(u, str) and u for u in uuids)
        or len(set(uuids)) != len(uuids)
    ):
        raise TaskExecutionError("昇腾设备 UUID 列表为空、格式错误或重复")
    return uuids


def check_docker_devices(spec: DeploySpec) -> None:
    uuids = assigned_uuids(spec)
    if uuids is None:
        return
    current = {g.uuid: g.ascend_phy_id for g in AscendCollector().collect()}
    ids = [current.get(u) for u in uuids]
    if None in ids or spec.extra_devices != ascend_devices(ids):
        raise TaskExecutionError("昇腾设备 UUID 与物理设备不匹配，请刷新节点后重新选卡")
