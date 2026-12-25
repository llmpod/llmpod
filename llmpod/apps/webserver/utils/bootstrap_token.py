"""短期节点引导令牌：绑定集群和接入模式，允许目标机修改其他安装参数。"""

from __future__ import annotations

import base64
import hmac
import json
import time
from hashlib import sha256
from typing import Literal


def bootstrap_signing_key(config) -> str:
    """与节点共享凭据隔离的引导签名密钥。"""
    from llmpod.core.secrets import ensure_secret_key

    return hmac.new(ensure_secret_key(config).encode(), b"llmpod/bootstrap/v2", sha256).hexdigest()


def _b64u(raw: bytes) -> str:
    """base64url 编码（去掉填充 ``=``，URL 安全）。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def mint_bootstrap_token(
    node_token: str,
    cluster_id: int,
    ttl: int,
    *,
    network_mode: Literal["direct", "tunnel"] = "direct",
    allow_mode_switch: bool = False,
) -> tuple[str, int]:
    """签发引导令牌。

    Args:
        node_token: HMAC 签名密钥（调用方传入用途隔离后的密钥）。
        cluster_id: 绑定的集群 ID（验签时会再比对，防跨集群挪用）。
        ttl: 有效期（秒）。
        network_mode: 首次接入模式，防止旧镜像忽略引导脚本中的隧道配置。

        allow_mode_switch: 允许引导端点同时提供另一种模式的独立令牌。

    Returns:
        ``(token, expires_at_unix)``。
    """
    exp = int(time.time()) + int(ttl)
    payload = {"cid": int(cluster_id), "exp": exp, "network_mode": network_mode}
    if allow_mode_switch:
        payload["switch"] = True
    return _sign(node_token, payload), exp


def _sign(node_token: str, payload: dict) -> str:
    payload_raw = json.dumps(payload, separators=(",", ":")).encode()
    payload_b64 = _b64u(payload_raw)
    sig = _b64u(hmac.new(node_token.encode(), payload_b64.encode(), sha256).digest())
    return f"{payload_b64}.{sig}"


def alternate_bootstrap_token(key: str, token: str, cluster_id: int, network_mode: str) -> str:
    """仅凭显式授权的签名生成另一模式的凭据，沿用原集群和绝对过期时间。"""
    if not verify_bootstrap_token(key, token, cluster_id, network_mode):
        return ""
    payload = json.loads(_b64u_decode(token.split(".", 1)[0]))
    if payload.get("switch") is not True:
        return ""
    other = "direct" if network_mode == "tunnel" else "tunnel"
    return _sign(key, {"cid": cluster_id, "exp": payload["exp"], "network_mode": other})


def verify_bootstrap_token(node_token: str, token: str, cluster_id: int, network_mode: str | None = None) -> bool:
    """验签、查过期并校验集群。

    任一不符（格式错、签名不符、已过期、cluster_id 不匹配）均返回 False；
    成功返回 True。签名比对用 ``hmac.compare_digest`` 防时序攻击。
    """
    try:
        payload_b64, sig_b64 = token.split(".", 1)
    except ValueError:
        return False

    expected = _b64u(hmac.new(node_token.encode(), payload_b64.encode(), sha256).digest())
    if not hmac.compare_digest(expected, sig_b64):
        return False

    try:
        data = json.loads(_b64u_decode(payload_b64))
        cid = int(data["cid"])
        exp = int(data["exp"])
    except (ValueError, KeyError, TypeError):
        return False

    # 握手阶段还没有 $hello。旧版引导令牌没有接入模式，仍可在有效期内使用。
    if network_mode is not None and data.get("network_mode", network_mode) != network_mode:
        return False
    if cid != int(cluster_id):
        return False
    if exp < time.time():
        return False
    return True


__all__ = ["alternate_bootstrap_token", "mint_bootstrap_token", "verify_bootstrap_token", "bootstrap_signing_key"]
