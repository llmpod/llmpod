"""网关与管理端共享的数据隧道状态和观测时间。"""

import asyncio
import time

from llmpod.db import get_redis


def status_key(node_id):
    return f"llmpod:tunnel:v1:status:{node_id}"


def status_value(status: str) -> str:
    return f"{status}|{int(time.time())}"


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
