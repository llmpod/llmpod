"""Data tunnel address, operational state and online status."""

import asyncio
import time
from enum import Enum, auto
from urllib.parse import urlsplit

from llmpod.config.constants import NodeStatus
from llmpod.core.advertise import manager_ws_url
from llmpod.core.exceptions import ConfigError
from llmpod.db import get_db_context, get_redis
from llmpod.models.node import Node
from llmpod.services.node_service import validate_cluster


def tunnel_url(settings):
    url = settings.proxy_tunnel_url.strip()
    if not url:
        base = settings.proxy_advertise_url.strip().rstrip("/")
        if base:
            url = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/ws/tunnel"
        else:
            manager = urlsplit(manager_ws_url())
            host = manager.hostname
            if host and ":" in host:
                host = f"[{host}]"
            url = f"{manager.scheme}://{host}:{settings.proxy_port}/ws/tunnel"
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"ws", "wss"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or not parsed.path
            or parsed.port == 0
        ):
            raise ValueError
    except ValueError as exc:
        raise ConfigError("请配置节点可达的 LLMPOD_PROXY_TUNNEL_URL（ws:// 或 wss://）") from exc
    return url


def status_key(node_id):
    return f"llmpod:tunnel:v1:status:{node_id}"


def status_value(status: str) -> str:
    return f"{status}|{int(time.time())}"


class TunnelState(Enum):
    ACTIVE = auto()
    DRAIN = auto()
    CLOSED = auto()


async def tunnel_state(node_id: str, cluster_id: int) -> TunnelState:
    """运维状态独立于控制连接：维护时排空，注销或集群停用时关闭。"""
    async with asyncio.timeout(4), get_db_context() as db:
        node = await db.get(Node, node_id)
        if not node or node.network_mode != "tunnel" or node.cluster_id != cluster_id:
            return TunnelState.CLOSED
        if not await validate_cluster(cluster_id, db):
            return TunnelState.CLOSED
        if node.status in (NodeStatus.MAINTENANCE, NodeStatus.DRAINED):
            return TunnelState.DRAIN
        return TunnelState.ACTIVE


async def enrich_tunnel_status(nodes):
    tunnels = [n for n in nodes if getattr(n, "network_mode", None) == "tunnel"]
    if not tunnels:
        return
    try:
        async with asyncio.timeout(1):
            states = await get_redis().mget([status_key(n.id) for n in tunnels])
    except Exception:
        states = [None] * len(tunnels)
    for node, state in zip(tunnels, states):
        # Older gateways only wrote online/offline. Redis TTL still determines freshness.
        status, _, observed = (state or "").partition("|")
        node.tunnel_status = status if status in {"online", "offline"} else "unknown"
        node.tunnel_observed_at = int(observed) if observed.isdecimal() and len(observed) <= 12 else None
