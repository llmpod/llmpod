"""Shared node credentials and WebSocket upgrade headers."""

import hmac
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple


def read_node_token(settings) -> str:
    if settings.node_token:
        return settings.node_token
    try:
        return Path(settings.node_token_file).read_text().strip()
    except FileNotFoundError:
        return ""


def node_headers(token: str, cluster_id: int, node_id: str) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}", "X-LLMPOD-Cluster-ID": str(cluster_id)}
    if node_id:
        headers["X-LLMPOD-Node-ID"] = node_id
    return headers


class NodeAdmission(NamedTuple):
    node_id: str
    cluster_id: int
    node_token: str
    bootstrap_token: str


def authenticate_node_headers(headers: Mapping[str, str], expected_token: str) -> NodeAdmission | None:
    """两条 WebSocket 在 accept 前使用相同的节点凭据。"""
    authorization = headers.get("authorization", "")
    scheme, separator, node_token = authorization.partition(" ")
    node_id = headers.get("x-llmpod-node-id", "")
    cluster_text = headers.get("x-llmpod-cluster-id", "")
    bootstrap_token = headers.get("x-llmpod-bootstrap-token", "")
    if (
        scheme.lower() != "bearer"
        or not separator
        or not 0 < len(node_token) <= 256
        or not node_token.isascii()
        or len(node_id) > 64
        or not cluster_text.isascii()
        or not cluster_text.isdecimal()
        or len(cluster_text) > 10
        or len(bootstrap_token) > 2048
    ):
        return None
    cluster_id = int(cluster_text)
    if cluster_id <= 0 or not expected_token or not hmac.compare_digest(node_token, expected_token):
        return None

    return NodeAdmission(node_id, cluster_id, node_token, bootstrap_token)
