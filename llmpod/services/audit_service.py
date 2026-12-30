"""审计记录的脱敏、构造与独立事务写入。

核心约束：审计写入用**独立 AsyncSession**（``AsyncSessionLocal`` 连接池），与业务事务
完全隔离——业务失败回滚后审计行照常落地，审计写入失败也只 ``log.error`` 绝不影响
业务响应（成功路径绝不因审计把已 commit 的业务改成 500）。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.models.audit_log import AuditLog

log = logging.getLogger("llmpod.services.audit")

# 独立 session 工厂（测试注入点）：默认为 AsyncSessionLocal；测试替换为内存工厂
# （FakeSession 不支持真正的独立连接提交，故独立 session 路径须注入真实/替换工厂）。
_session_factory: Callable[[], AsyncSession] | None = None

# 请求参数脱敏：键名命中这些片段（大小写不敏感）→ 值打码 ``***``。
# ``auth`` 单列覆盖 source_auth（模型来源凭据，键名不含 token/secret 等片段）；
# 宁可多打码（如 *_author 这类键名罕见）也不能漏过任何凭据形态的键。
_SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|pwd|secret|token|credential|auth|authorization|api[_-]?key)", re.IGNORECASE
)
# detail JSONB 序列化上限（字节），超限截断并加标记，防超大 body 撑爆审计行。
_MAX_DETAIL_BYTES = 4096


def _sanitize_value(value: Any) -> Any:
    """递归脱敏：dict 键命中敏感片段→``***``，list/tuple 递归，其余原样。"""
    if isinstance(value, dict):
        return {
            (str(k)): ("***" if _SENSITIVE_KEY_PATTERN.search(str(k)) else _sanitize_value(v)) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(v) for v in value]
    return value


def sanitize_params(params: Any) -> Any:
    """请求参数脱敏快照：敏感键打码；JSON 序列化超 4KB 截断加标记。

    正常返回脱敏后的 dict；超限时返回 ``{"_truncated": True, "data": "<前 4KB JSON>"}``。
    截断按字节计（非字符），多字节 UTF-8 内容不会超限。
    """
    cleaned = _sanitize_value(params)
    serialized = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(serialized.encode("utf-8")) <= _MAX_DETAIL_BYTES:
        return cleaned
    truncated = serialized.encode("utf-8")[:_MAX_DETAIL_BYTES].decode("utf-8", errors="ignore")
    return {"_truncated": True, "data": truncated}


def _clamp_resource_id(resource_id: str) -> str | None:
    """resource_id 归一化：空串→None；超 ``AuditLog.RESOURCE_ID_MAX_CHARS`` 列宽收短。

    PG 对 VARCHAR 超宽直接拒写，而审计写入失败只留 error 日志（绝不抛）——不收短
    等于审计行整条静默丢失。这里只做硬截断兜底；批量等天然超宽的生产者应自己先
    收成可读的快照（如端点批量登记的「前几个 id…共N个」），别依赖这里的硬切。
    """
    if not resource_id:
        return None
    if len(resource_id) <= AuditLog.RESOURCE_ID_MAX_CHARS:
        return resource_id
    log.warning("审计 resource_id 超列宽 %d，硬截断（action 侧应自收短）", len(resource_id))
    return resource_id[: AuditLog.RESOURCE_ID_MAX_CHARS]


def _default_session_factory() -> AsyncSession:
    """默认独立 session 工厂（运行时取全局 AsyncSessionLocal，避免 import 期捕获 None）。"""
    from llmpod.db.pg import AsyncSessionLocal

    if AsyncSessionLocal is None:
        raise RuntimeError("PostgreSQL 未初始化（AsyncSessionLocal 为 None）")
    return AsyncSessionLocal()


async def _write_audit(entry: AuditLog) -> None:
    """独立 session 落一行审计；任何失败只 ``log.error``，绝不抛出。"""
    factory = _session_factory or _default_session_factory
    try:
        session = factory()
        try:
            session.add(entry)
            await session.commit()
        finally:
            await session.close()
    except Exception:
        log.error(
            "审计写入失败 action=%s resource=%s actor=%s:%s",
            entry.action,
            entry.resource_type,
            entry.actor_type,
            entry.actor_id,
            exc_info=True,
        )


def build_audit_row(
    *,
    actor_type: str = "user",
    actor_id: int,
    action: str,
    actor_name: str = "",
    tenant_id: int | None = None,
    resource_type: str = "",
    resource_id: str = "",
    result: str = "success",
    detail: dict | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """构建一条审计行，统一字段归一化（空串→None、``detail`` 兜底空 dict、
    ``resource_id`` 超列宽收短）。

    唯一定义处：``write_audit`` / 装饰器 ``_record`` / 数据面音色审计
    （voices_api，事务内落行）三条路径共用，避免字段约定（空串 vs None、
    ``result`` 默认值）在多处漂移。需要独立 session 落库用 ``write_audit``，
    要在调用方事务内落行时用本函数 + ``session.add``。
    """
    return AuditLog(
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=actor_name or None,
        tenant_id=tenant_id,
        action=action,
        result=result,
        resource_type=resource_type or None,
        resource_id=_clamp_resource_id(resource_id),
        detail=detail or {},
        ip_address=ip_address or None,
    )


async def write_audit(
    *,
    actor_type: str = "user",
    actor_id: int = 0,
    action: str,
    actor_name: str = "",
    tenant_id: int | None = None,
    resource_type: str = "",
    resource_id: str = "",
    result: str = "success",
    detail: dict | None = None,
    ip_address: str | None = None,
) -> None:
    """独立 session 落一条审计（与业务事务隔离）。"""
    await _write_audit(
        build_audit_row(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            actor_name=actor_name,
            tenant_id=tenant_id,
            resource_type=resource_type,
            resource_id=resource_id,
            result=result,
            detail=detail,
            ip_address=ip_address,
        )
    )
