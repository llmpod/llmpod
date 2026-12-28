"""节点信息实体: manager 端维护的每个 worker 连接状态。

Hub 使用此类注册每个在线 worker; on_hello 创建,
on_heartbeat 更新 last_heartbeat, on_close 移除。
"""

from __future__ import annotations

from ..schemas.system import NodeReport


class NodeInfo:
    """Manager 端的 worker 连接注册信息: node_id, channel, info, last_heartbeat, upgrade_message。"""

    def __init__(self, node_id: str, channel, info: NodeReport):
        self.node_id = node_id
        self.channel = channel
        self.info = info
        self.last_heartbeat: float | None = None
        # 本连接最近一次升级结果摘要（$node_upgrade_result 回传时写入，供节点详情展示）
        self.upgrade_message: str | None = None
        # 只保留当前控制连接协商时的错误，心跳不会覆盖，重连时重新判断。
        self.tunnel_error: str | None = None
