"""网关与管理端共享的数据隧道状态和观测时间。"""

import time


def status_key(node_id: str) -> str:
    return f"llmpod:tunnel:v1:status:{node_id}"


def status_value(status: str) -> str:
    return f"{status}|{int(time.time())}"


def parse_status(state: str | None) -> tuple[str, int | None]:
    """兼容旧网关只写状态的格式，时效性仍由 Redis TTL 决定。"""
    status, _, observed = (state or "").partition("|")
    return (
        status if status in {"online", "offline"} else "unknown",
        int(observed) if observed.isdecimal() and len(observed) <= 12 else None,
    )
