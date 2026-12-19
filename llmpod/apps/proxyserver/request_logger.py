"""管道末尾异步记账（写入路径）。

流程：截断 → （快照开关开启时）put 请求/响应两块（gzip 内容寻址）→ 写 PG
计量行。开关关闭只落计量行（snapshot_disabled=true），不产生块文件。
原文按需排障口径直接落块（含用户嵌在 body 里的自家凭据），不做脱敏。
容错：块写失败 → 计量行仍落库（refs 置空 + 告警）——计量不丢；
行写失败 → 块留着无害（无引用块由轮转兜底）。
调用方以 fire-and-forget task 执行（不阻塞已产出响应）。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, cast

from sqlalchemy import Table
from sqlalchemy.exc import DBAPIError, DataError, IntegrityError

from llmpod.apps.proxyserver.bodystore import BodyStore
from llmpod.apps.proxyserver.routing import compute_conv_prefix_hash, prefix_hash_needs_worker
from llmpod.apps.proxyserver.usage_cache import (
    extract_cached_tokens,
    extract_reasoning_tokens,
    upstream_metrics,
    usage_totals,
)
from llmpod.config.enums import UsageSource
from llmpod.config.operations import (
    IMAGE_OPERATIONS,
    OPENAI_AUDIO_SPEECH,
    TRANSCRIPTION_OPERATIONS,
)
from llmpod.core.encoding import canonical_json, lenient_utf8
from llmpod.models import RequestLog
from llmpod.models.request_log import PROVIDER_NAME_MAX_CHARS

log = logging.getLogger("llmpod.proxyserver.logger")

DEFAULT_MAX_FIELD_BYTES = 32 * 1024
_MAX_LIST_ITEMS = 100  # 数组最多保留条数（防 token_ids 等大数组撑爆 BodyStore）
_TRUNCATE_SUFFIX = "…[truncated]"
# 2,000 条流同时结束时可合并为 8 笔事务，减少日志写入争抢 PG 临时连接。
_LOG_BATCH_SIZE = 256
# 计量行无需读回自增主键和创建时间，交给数据库按表定义生成。
_INSERT_LOGS = cast(Table, RequestLog.__table__).insert().inline()


def _clip_upstream_name(name: str | None) -> str | None:
    """按列宽截断上游展示名（部署名/端点名 → request_log.provider_name）。

    展示名取自端点 ``name``（本地=部署名、外部=登记名，上限 255），而列只有
    ``PROVIDER_NAME_MAX_CHARS``。不截断的话超长 INSERT 会被 PG 拒绝，而落账是
    fire-and-forget（异常只告警不抛）——结果是**整条调用日志与计量数据被静默丢掉**。
    宁可显示名截断，不可丢计量。按 Python 码点切片（切片本身钳制越界，短名原样返回），
    不会切出半个字符；列放宽到 255 后可删掉本函数（需带迁移）。
    """
    return name if name is None else name[:PROVIDER_NAME_MAX_CHARS]


@dataclass
class _PreparedRow:
    """计量行需要的块引用、用量和会话前缀指纹。"""

    request_ref: str | None
    response_ref: str | None
    prefix_hash: str | None
    truncated: bool
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int | None
    reasoning_tokens: int | None


@dataclass
class RequestLogRecord:
    """一次调用的完整记账输入（管道各处收集，末尾一次落账）。"""

    api_key_id: int
    model_alias: str
    operation: str
    status: str
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    tenant_id: int | None = None
    served_model: str | None = None
    protocol: str | None = None
    engine: str | None = None
    upstream_type: str | None = None
    # 上游展示名（快照自端点 name：本地=部署名，外部=端点名）。字段名沿用 provider_name
    # 是对齐 request_log 列名与前端 JSON 契约，语义已不是「供应商」；超列宽由
    # _clip_upstream_name 在写库处截断
    provider_name: str | None = None
    endpoint_id: int | None = None
    # 选路上游的原因（affinity / weighted / failover_affinity / failover_weighted）：
    # endpoint_id 只说落到哪，这一列说为什么落到那——排查「会话怎么被甩到别的供应商」
    # 靠它一眼分开缓存优先与负载均衡，见 routing.selector.route_reason
    route_reason: str | None = None
    retry_count: int = 0
    usage: dict | None = None
    usage_estimated: bool = False
    cost: Decimal | None = None
    latency_ms: int | None = None
    # 首帧延迟：仅流式有值（非流式拿不到「首帧」这个时点），吐字速度的分母靠它
    ttft_ms: int | None = None
    # 上游结束原因原样存（openai finish_reason / anthropic stop_reason）：截断率
    # 的判定靠它，不用 truncated（那是日志快照是否截断 body，两码事）
    finish_reason: str | None = None
    http_status: int | None = None
    request_payload: dict | None = None
    response_payload: dict | None = None
    error_message: str | None = None
    error_detail: str | None = None
    # 多模态计量（build_record 从 usage 抽取填入）：STT 秒数 / 文生图张数与
    # 计费档上界 / 请求原始 size 串——列注释见 RequestLog ORM
    stt_seconds: Decimal | None = None
    image_count: int | None = None
    image_size_tier: int | None = None
    image_size: str | None = None


def sanitize_response_payload(operation: str, payload: Any) -> Any:
    """落账前把图像 base64 换成占位符（只改快照副本，不影响回给客户端的响应）。

    主流图像响应单张 b64 有 1–8 MB，撞 32KB 单字段截断后会写出**不可解析的残片**，
    既占块容量又毫无排障价值。换成 ``[b64_json omitted: N chars]`` 保留「有图」这个
    事实；``url`` 很短且能直接复现，保留。
    """
    if operation not in IMAGE_OPERATIONS or not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if not isinstance(data, list):
        return payload
    # 无一张带 b64 时原样返回（不新建列表）：这个函数在每次落账的热路径上
    if not any(isinstance(i, dict) and isinstance(i.get("b64_json"), str) and i["b64_json"] for i in data):
        return payload
    out = dict(payload)
    items = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("b64_json"), str) and item["b64_json"]:
            item = dict(item)
            item["b64_json"] = f"[b64_json omitted: {len(item['b64_json'])} chars]"
        items.append(item)
    out["data"] = items
    return out


def _truncate_strings(obj: Any, max_bytes: int) -> tuple[Any, bool]:
    """递归截断超长字段：字符串按 max_bytes 截断，数组按条数上限截断（超限标 truncated）。"""
    truncated = False

    def walk(node):
        nonlocal truncated
        if isinstance(node, str):
            raw = lenient_utf8(node)  # 坏字符（孤立代理项）在此不炸，见 core.encoding
            if len(raw) <= max_bytes:
                return node
            truncated = True
            return raw[:max_bytes].decode(errors="ignore") + _TRUNCATE_SUFFIX
        if isinstance(node, list):
            if len(node) > _MAX_LIST_ITEMS:
                truncated = True
                kept = [walk(x) for x in node[:_MAX_LIST_ITEMS]]
                kept.append(f"…[{len(node) - _MAX_LIST_ITEMS} more items]")
                return kept
            return [walk(x) for x in node]
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        return node

    return walk(obj), truncated


def _multimodal_metering(record: RequestLogRecord) -> tuple[UsageSource | None, dict | None]:
    """只记上游实际报告的数值，不把本地媒体时长、成品数或估算值混入对账用量。"""
    usage = record.usage or {}
    if record.operation in TRANSCRIPTION_OPERATIONS:
        source = usage.get("usage_source")
    elif record.operation in IMAGE_OPERATIONS and "images" in usage:
        source = UsageSource.DELIVERED
    elif record.operation == OPENAI_AUDIO_SPEECH and usage:
        source = UsageSource.ESTIMATED if record.usage_estimated else UsageSource.UPSTREAM
    else:
        return None, None
    return source, upstream_metrics(usage.get("upstream_usage")) or None


def _is_row_error(exc: Exception) -> bool:
    """仅对明确拒绝数据的错误拆批。连接中断或提交结果未知时不能重放。"""
    if isinstance(exc, (DataError, IntegrityError)):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    # SQLAlchemy 的 asyncpg 方言将字段超长等数据异常包装为通用 DBAPIError。
    sqlstate = getattr(exc.orig, "sqlstate", None)
    return isinstance(sqlstate, str) and sqlstate.startswith("22")


@dataclass
class _LogBatch:
    rows: list[dict[str, Any]] = field(default_factory=list)
    writing: asyncio.Event | None = None


class RequestLogger:
    """异步记账器（BodyStore 块 + PG 计量行；db_factory 生产用，db 直传测试用）。

    ``snapshot_enabled``（同步回调，返回 bool）为 False 时只落计量行、不写 body
    块（request_log.snapshot_disabled=true）——管理端「记录请求体」开关（系统
    设置，默认关）经此生效，生产接线读配置快照的内存字段。缺省 None 同样视为
    关（fail-safe：漏接开关的调用点宁可少一份排障快照，不默认写明文 body）。
    """

    def __init__(
        self,
        db_factory,
        store: BodyStore,
        *,
        max_field_bytes: int = DEFAULT_MAX_FIELD_BYTES,
        snapshot_enabled: Callable[[], bool] | None = None,
    ):
        self._db_factory = db_factory
        self._store = store
        self._max_field_bytes = max_field_bytes
        self._snapshot_enabled = snapshot_enabled
        self._batch = _LogBatch()

    async def _insert(self, rows: list[dict[str, Any]]) -> None:
        async with self._db_factory() as session:
            await session.execute(_INSERT_LOGS, rows)

    async def _enqueue(self, row: dict[str, Any]) -> None:
        batch = self._batch
        batch.rows.append(row)
        if len(batch.rows) == _LOG_BATCH_SIZE:
            self._batch = _LogBatch()
        # 由现有日志任务写入，停机时仍可等待提交。写者结束一次唤醒整批。
        # 聚合时写者被取消，等待者可接管。开始写库前移走 rows，提交结果未知时不重放。
        while batch.writing is not None:
            await batch.writing.wait()
        if not batch.rows:
            return
        done = batch.writing = asyncio.Event()
        try:
            if self._batch is batch:
                await asyncio.sleep(0.010)
                if self._batch is batch:
                    self._batch = _LogBatch()
            rows, batch.rows = batch.rows, []
            try:
                await self._insert(rows)
            except Exception as exc:
                if not _is_row_error(exc):
                    log.exception("request_log batch failed (request_ids=%s)", [item["request_id"] for item in rows])
                    return
                if len(rows) == 1:
                    raise
                for item in rows:
                    try:
                        await self._insert([item])
                    except Exception:
                        log.exception("request_log insert failed (request_id=%s)", item["request_id"])
        finally:
            batch.writing = None
            done.set()

    async def log(self, record: RequestLogRecord, db=None) -> None:
        """落账一次调用；块失败降级、行失败告警，均不抛（fire-and-forget 语义）。

        快照写盘和变长前缀指纹计算在线程池执行，避免阻塞在途流式响应。
        """
        snapshot_on = False
        if self._snapshot_enabled is not None:
            try:
                snapshot_on = bool(self._snapshot_enabled())
            except Exception:  # noqa: BLE001 — 开关读取失败按关处理，不丢计量
                log.exception("snapshot switch read failed (request_id=%s)", record.request_id)
        if snapshot_on or prefix_hash_needs_worker(record.operation, record.request_payload):
            prepared = await asyncio.to_thread(self._prepare, record, snapshot_on)
        else:
            prepared = self._prepare(record, False)

        source, upstream = _multimodal_metering(record)
        row = dict(
            request_id=record.request_id,
            tenant_id=record.tenant_id,
            api_key_id=record.api_key_id,
            model_alias=record.model_alias,
            served_model=record.served_model,
            operation=record.operation,
            protocol=record.protocol,
            engine=record.engine,
            upstream_type=record.upstream_type,
            provider_name=_clip_upstream_name(record.provider_name),
            endpoint_id=record.endpoint_id,
            route_reason=record.route_reason,
            retry_count=record.retry_count,
            prompt_tokens=prepared.prompt_tokens,
            completion_tokens=prepared.completion_tokens,
            total_tokens=prepared.total_tokens,
            usage_estimated=record.usage_estimated,
            usage_source=source,
            upstream_usage=upstream,
            cached_tokens=prepared.cached_tokens,
            reasoning_tokens=prepared.reasoning_tokens,
            stt_seconds=record.stt_seconds,
            image_count=record.image_count,
            image_size_tier=record.image_size_tier,
            image_size=record.image_size,
            cost=record.cost,
            latency_ms=record.latency_ms,
            ttft_ms=record.ttft_ms,
            finish_reason=record.finish_reason,
            status=record.status,
            http_status=record.http_status,
            request_ref=prepared.request_ref,
            response_ref=prepared.response_ref,
            conv_prefix_hash=prepared.prefix_hash,
            truncated=prepared.truncated,
            snapshot_disabled=prepared.request_ref is None and prepared.response_ref is None,
            error_message=record.error_message,
            error_detail=record.error_detail,
        )
        try:
            if db is not None:
                db.add(RequestLog(**row))
                await db.flush()
                await db.commit()
            elif self._db_factory is not None:
                await self._enqueue(row)
            else:
                log.error("request_log drop: no db session (request_id=%s)", record.request_id)
        except Exception:  # noqa: BLE001 — 行写失败块留着无害
            log.exception("request_log insert failed (request_id=%s)", record.request_id)

    def _prepare(self, record: RequestLogRecord, snapshot_enabled: bool) -> _PreparedRow:
        """按开关写快照，提取用量和会话前缀指纹。

        snapshot_enabled=False 时截断与块写都跳过（truncated 标记只描述落盘快照，
        不落块即无从截断），计量行照落。
        """
        request_ref = response_ref = None
        req_trunc = resp_trunc = False
        if snapshot_enabled:
            req_obj, req_trunc = _truncate_strings(record.request_payload, self._max_field_bytes)
            resp_obj, resp_trunc = _truncate_strings(
                sanitize_response_payload(record.operation, record.response_payload), self._max_field_bytes
            )
            try:
                if req_obj is not None:
                    request_ref = self._store.put(lenient_utf8(canonical_json(req_obj)))
                if resp_obj is not None:
                    response_ref = self._store.put(lenient_utf8(canonical_json(resp_obj)))
            except Exception:  # noqa: BLE001 — 块写失败不丢计量
                log.exception("body store put failed (request_id=%s)", record.request_id)
                request_ref = response_ref = None

        prompt, completion, total = usage_totals(record.usage)

        prefix_hash = None
        if record.request_payload is not None:
            prefix_hash = compute_conv_prefix_hash(record.operation, record.request_payload)

        return _PreparedRow(
            request_ref=request_ref,
            response_ref=response_ref,
            prefix_hash=prefix_hash,
            truncated=req_trunc or resp_trunc,
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            cached_tokens=extract_cached_tokens(record.usage),
            reasoning_tokens=extract_reasoning_tokens(record.usage),
        )
