"""API 网关请求生命周期：准入 + 转发 + usage 落账 + 计费记账。

路由层只声明 operation 与客户端工厂，其余（鉴权 → 授权 → 限流 → 余额预扣 → 配额 →
选择器 → 协议转发 → 整形 → usage 落账 → 结算/退款 → 记账）在此统一编排。协议相关的
只有三处，且都经 operation 推导：入站鉴权头形态（x-api-key / Bearer 等价接受）、
拒绝响应的错误信封（Anthropic 客户端解析不了 OpenAI 形状）、转发携带的客户端协商头
（anthropic-version / anthropic-beta，见 protocol.base 的 PASSTHROUGH_HEADERS）。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from llmpod.apps.proxyserver.authn import ApiKeyContext, authenticate
from llmpod.apps.proxyserver.authz import AuthorizationError, authorize
from llmpod.apps.proxyserver.billing import HeldReservation, InsufficientBalance, KeyBudgetExceeded
from llmpod.apps.proxyserver.limits import (
    QuotaCounters,
    QuotaExceededError,
    RateLimitError,
    RateLimiter,
    ReservedUsage,
    write_usage_counters,
)
from llmpod.apps.proxyserver.multipart_in import FormReadError, form_loggable, form_reject_parts, read_multipart
from llmpod.apps.proxyserver.usage_cache import normalize_anthropic_usage
from llmpod.apps.proxyserver.voice import VoiceError, resolve_voice, speech_voice_argument
from llmpod.apps.proxyserver.pricing import (
    _extract_max_tokens,
    complete_chat_usage,
    compute_cost,
    estimate_cost,
    estimate_prompt_tokens,
    estimate_text_tokens,
    metering_columns,
    parse_image_count,
    stt_settle_seconds,
)
from llmpod.apps.proxyserver.protocol import (
    ADAPTERS,
    ProtocolAdapter,
    UploadPart,
    UpstreamResponseError,
    collect_passthrough_headers,
)
from llmpod.apps.proxyserver.protocol.audio import has_local_audio_reference
from llmpod.apps.proxyserver.protocol.openai import chat_output_parts
from llmpod.apps.proxyserver import metrics as proxy_metrics
from llmpod.apps.proxyserver.request_body import BodyTooLargeError, read_json_bounded
from llmpod.apps.proxyserver.request_logger import RequestLogRecord
from llmpod.apps.proxyserver.routing import compute_boundary_hashes, route_reason
from llmpod.apps.proxyserver.routing.health import (
    Attempt,
    Caller,
    Failure,
    UpstreamDeadlineExceeded,
    classify,
    response_status,
    retry_after,
)
from llmpod.apps.proxyserver.snapshot import MaintenanceState, RouteEntry, RouteTarget
from llmpod.config.constants import PLATFORM_PROXY_KEY_NAME
from llmpod.config.enums import AffinityFailoverPolicy, UsageSource
from llmpod.config.operations import (
    ANTHROPIC_MESSAGES,
    IMAGE_OPERATIONS,
    OPENAI_AUDIO_SPEECH,
    OPENAI_CHAT,
    OPENAI_IMAGES_EDITS,
    TRANSCRIPTION_OPERATIONS,
)
from llmpod.config.settings import settings
from llmpod.utils.async_cleanup import finish_cleanup
from llmpod.tunnel.h2_session import TunnelBusy, Unavailable

log = logging.getLogger("llmpod.proxyserver")
_SSE_WRITE_LIMIT = 16 * 1024  # 合并上限，单帧超过该大小时仍完整交付。


class HandledError(Exception):
    """管道已归一为标准错误体（携带响应，路由层直接返回）。

    ``reject_reason`` 非空表示该错误属于「准入拒绝」（未触达上游）：
    收口处据此打拒绝指标点（rejects_total 按原因聚合）。拒绝不写
    request_log（行缺模型/Key/用量，且 401 可刷库）；``meta`` 携带拒绝
    时刻已知的部分维度（Key/租户/模型名，选路前部分字段为空）。
    """

    def __init__(self, response: JSONResponse, *, reject_reason: str | None = None, meta: dict | None = None):
        self.response = response
        self.reject_reason = reject_reason
        self.meta = meta or {}


def openai_error(status: int, message: str, err_type: str, code: str) -> JSONResponse:
    """OpenAI 错误体（引擎身份不泄露）。"""
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": err_type, "code": code}},
    )


# Anthropic 错误体的 type 取值由 HTTP 状态推导（Anthropic 无 code 字段，只有 type）。
# 只列本管道真的会产生的状态：准入链的 400/401/402/403/404/429/503 与上游归一后的
# 429/504/502（见 _upstream_status）及透传的 400/413/422。未命中的状态回落到
# api_error——客户端按状态码选异常类，type 只影响展示文案。
_ANTHROPIC_ERROR_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    422: "invalid_request_error",
    429: "rate_limit_error",
}


def anthropic_error(status: int, message: str) -> JSONResponse:
    """Anthropic 错误体：``{"type":"error","error":{"type","message"}}``。

    Anthropic SDK 只认这个信封——返回 OpenAI 形状的 ``{"error":{...}}`` 时
    客户端解析不出 message，报错会在 SDK 层退化成无信息量的通用异常。
    """
    return JSONResponse(
        status_code=status,
        content={
            "type": "error",
            "error": {"type": _ANTHROPIC_ERROR_TYPES.get(status, "api_error"), "message": message},
        },
    )


def error_response(protocol: str, status: int, message: str, err_type: str, code: str) -> JSONResponse:
    """按协议出错误体：anthropic 走 Anthropic 信封，其余走 OpenAI 信封。

    两种信封承载的信息不同（Anthropic 无 code，type 由状态推导），故 anthropic
    分支忽略 err_type/code——调用方仍照常传，保持单一调用形态。
    """
    if protocol == "anthropic":
        return anthropic_error(status, message)
    return openai_error(status, message, err_type, code)


def upstream_error_response(e: Exception, protocol: str = "openai") -> JSONResponse:
    """上游异常归一：部分 4xx 透传、隧道满载 503、超时 504、其余 502。

    状态判定只走 :func:`_upstream_status`（与错误落账同源），避免两处
    isinstance 规则各自演化出现「落账 504、响应 502」的漂移。
    """
    status = _upstream_status(e)
    if status == 503:
        return error_response(protocol, 503, "tunnel capacity exhausted", "service_unavailable", "tunnel_busy")
    if status == 429:
        return _rate_limited_response(protocol, retry_after(e))
    if status == 504:
        return error_response(protocol, 504, "upstream timeout", "api_error", "upstream_timeout")
    if status in _UPSTREAM_PASSTHROUGH_STATUSES:
        message = _upstream_reject_message(e, status)
        return error_response(protocol, status, message, "invalid_request_error", "upstream_rejected")
    return error_response(protocol, 502, "upstream error", "api_error", "bad_gateway")


def _rate_limited_response(protocol: str, delay: int) -> JSONResponse:
    response = error_response(protocol, 429, "upstream rate limited", "rate_limit_error", "engine_rate_limited")
    response.headers["Retry-After"] = str(delay)
    return response


_UPSTREAM_PASSTHROUGH_STATUSES = frozenset({400, 413, 422})


def _upstream_status(e: Exception) -> int:
    """上游失败的对外状态码，错误落账与响应归一共用。

    上游 400/413/422 是对「这个请求」的拒绝（超长、参数非法、body 结构不合法），
    换个端点大概率同样被拒：归成 502 会把客户端自己的问题误标成网关故障，带自动
    重试的客户端（agent/SDK）会对必然再被拒的请求反复重试；原码透传让客户端第一
    次就拿到可分类的真实原因。401/403/404 不透传——它们说的是平台侧与上游之间
    的事（端点密钥配错、路径/模型名配错），回给客户端 401 会被理解成「客户端自己
    的 Key 失效」，误导排障方向，仍归 502。
    """
    if isinstance(e, TunnelBusy):
        return 503
    code = response_status(e)
    if code == 429 or code in _UPSTREAM_PASSTHROUGH_STATUSES:
        return code
    return 504 if isinstance(e, httpx.TimeoutException) else 502


def _upstream_error_message(e: Exception) -> str:
    """上游失败原因（不暴露端点 URL，仅状态/类型，供 request_log.error_message）。"""
    if isinstance(e, httpx.HTTPStatusError):
        return f"upstream HTTP {e.response.status_code}"
    if isinstance(e, UpstreamResponseError) and e.upstream_status:
        return f"upstream response error {e.upstream_status}"
    return f"upstream {type(e).__name__}"


def _upstream_error_detail(e: Exception) -> str | None:
    """上游错误原文，供 request_log.error_detail（仅管理员视图返回）。

    管理员有全系统可见权（拓扑/端点/key 本就可见），原文直存保真排障——只做
    500 字符截断防超长错误体撑爆列。取不到原文（连接层异常）返回 None。
    """
    if isinstance(e, UpstreamResponseError):
        return str(e)
    if not isinstance(e, httpx.HTTPStatusError):
        return None
    try:
        body = e.response.text
    except Exception:
        return None
    if not body:
        return None
    if len(body) > 500:
        body = body[:500] + "…[truncated]"
    return body


def _upstream_reject_message(e: Exception, status: int) -> str:
    """上游 4xx 透传时给客户端看的原因：优先取上游错误体的 error.message 字段。

    openai 系与 anthropic 系的错误体都是 ``{"error": {"message": ...}}`` 信封
    （vLLM 同构），这段原文（如「超过最大上下文长度」）正是客户端排障需要的
    信息；只透传这一个字段，不透传整个错误体。取不到（非 JSON / 无该字段 /
    流式响应错误体未预读）时退回状态码短句，客户端至少保有可分类的状态码。
    """
    if isinstance(e, httpx.HTTPStatusError):
        try:
            dumped = e.response.json()
        except Exception:
            dumped = None
        error = dumped.get("error") if isinstance(dumped, dict) else None
        text = error.get("message") if isinstance(error, dict) else None
        if isinstance(text, str) and text.strip():
            text = text.strip()
            return text[:300] + "…" if len(text) > 300 else text
    return f"upstream rejected request (HTTP {status})"


def _current_attempt(runtime, attempt: Attempt) -> bool:
    engine = attempt.target.engine
    if engine is None or (engine.mode == "direct" and attempt.probe is None):
        return True
    probe = runtime.tunnels.probes.get(engine)
    return probe is not None and probe is attempt.probe and probe.session is runtime.tunnels.session(engine)


def _note_failure(runtime, attempt: Attempt, error: Exception, *, has_backup: bool = False) -> None:
    if not _current_attempt(runtime, attempt):
        return
    kind = classify(error)
    if isinstance(error, UpstreamDeadlineExceeded) and has_backup:
        kind = Failure.SLOW
    if attempt.caller.operation in IMAGE_OPERATIONS and kind == Failure.UNCERTAIN:
        # 部分绘图上游用空结果或无状态的 error 帧表达内容拒绝。
        if not isinstance(error, httpx.RequestError) and response_status(error) is None:
            kind = Failure.REJECTED
    attempt.health.failure(attempt, kind, delay=retry_after(error) if kind == Failure.RATE_LIMIT else 1)
    if kind in (Failure.CONNECT, Failure.UNCERTAIN, Failure.SLOW) and attempt.target.engine:
        runtime.tunnels.suspect(attempt.target.engine)


def _face_candidates(entry: RouteEntry, operation: str) -> tuple[RouteTarget, ...]:
    """按请求协议族挑选候选端点；端点声明的 operations 不参与运行时候选过滤，也不做协议转换。"""
    protocol = ADAPTERS[operation].protocol
    return tuple(t for t in entry.targets if t.protocol == protocol)


def _note_endpoint_success(runtime, attempt: Attempt, hashes: list[str] | None, scope: str) -> None:
    """端点本轮已证健康：清零失败计数 + 亲和写/改绑。

    只在「确有产出」后调用（非流式 forward 返回完整响应 / 流式生成器走完）：选中即写
    会把失败端点固定；每次成功都重写也顺带刷新 TTL——会话活着就一直绑定，空闲到期
    自然解除。
    """
    target = attempt.target
    if not _current_attempt(runtime, attempt):
        return
    if not attempt.health.success(attempt):
        return
    if target.engine:
        runtime.tunnels.succeeded(target.engine)
    runtime.selector.bind_affinity(hashes, target.endpoint_id, scope=scope)


def _inbound_candidates(request: Request, protocol: str) -> list[str]:
    """从请求头取明文 Key 候选：``x-api-key`` 与 ``Authorization: Bearer`` 等价接受。

    两种形态对应两套客户端：Anthropic SDK 只发 ``x-api-key``（不发 Authorization），
    OpenAI SDK 只发 Bearer。有些客户端/中间件两个头都带（比如网关注入了自己的
    x-api-key），其中一个是陈旧值——按头形态定优先级会让「多带一个头」反而把
    原本能过的请求打成 401，故两个候选都取出、任一校验通过即放行。按协议把
    常见形态排前，让绝大多数请求第一个候选就命中，不为叠加头的少数派多付一次
    鉴权往返。
    """
    api_key = request.headers.get("x-api-key")
    auth = request.headers.get("Authorization", "")
    bearer = auth[len("Bearer ") :] if auth.startswith("Bearer ") else None

    if protocol == "anthropic":
        preferred, other = api_key, bearer
    else:
        preferred, other = bearer, api_key
    out: list[str] = []
    if preferred:
        out.append(preferred)
    if other and other != preferred:
        out.append(other)
    return out


async def authenticate_http(request: Request, db, redis, *, protocol: str = "openai") -> ApiKeyContext:
    """校验入站 Key；缺失/无效 raise HandledError(401)。"""
    candidates = _inbound_candidates(request, protocol)
    if not candidates:
        raise HandledError(
            error_response(protocol, 401, "missing api key", "invalid_request_error", "invalid_api_key"),
            reject_reason="invalid_key",
        )
    for plaintext in candidates:
        ctx = await authenticate(db, redis, plaintext, client_ip=request.client.host if request.client else None)
        if ctx is not None:
            return ctx
    raise HandledError(
        error_response(protocol, 401, "invalid api key", "invalid_request_error", "invalid_api_key"),
        reject_reason="invalid_key",
    )


async def admit_inference_request(
    runtime, request: Request, db, redis, *, operation: str, payload: dict, request_id: str
) -> tuple[ApiKeyContext, RouteEntry, HeldReservation | None, ReservedUsage]:
    """准入：鉴权 → 授权 → 限流 → 配额 → 余额预扣；异常归一为标准错误体。

    顺序约定：配额在预扣之前——预扣之后的任何拒绝路径都要走退款，能前置拒绝的
    就不碰钱。预扣是最后一级，准入通过即「一定会有转发尝试或显式退款」。
    返回值带 hold guard（钱）与 ReservedUsage guard（TPM/配额占位）：结算与
    归还语义见各 guard；占位后的任何失败路径统一归还，不留计数给被拒请求。
    """
    # 拒绝响应按请求协议出信封（Anthropic 客户端解析不了 OpenAI 形状）
    protocol = ADAPTERS[operation].protocol
    ctx = await authenticate_http(request, db, redis, protocol=protocol)

    # 维护模式：租户 Key 全拒（平台直发 Key tenant_id=None 放行）。拒绝即未触达
    # 上游，走 reject 计数、不落 request_log。判定口径抽自 maintenance_reject，
    # 与 /v1/models 共用（改策略只改一处）。
    snapshot = await runtime.get_or_build(db)
    maintenance_rejected = maintenance_reject(snapshot.maintenance, ctx, protocol=protocol)
    if maintenance_rejected is not None:
        raise HandledError(
            maintenance_rejected,
            reject_reason="maintenance",
            meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id},
        )

    model_name = payload.get("model")
    if not model_name:
        raise HandledError(
            error_response(protocol, 400, "missing model", "invalid_request_error", "missing_model"),
            reject_reason="missing_model",
            meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id},
        )
    # 快照命中直接用；快照还没轮到的名字（新增路由/刚绑成员）回源点查，
    # 发布后立即可用，不必等下一个轮询周期
    entry = await runtime.resolve(db, model_name)
    if entry is None:
        raise HandledError(
            error_response(
                protocol, 404, f"model {model_name!r} not found", "invalid_request_error", "model_not_found"
            ),
            reject_reason="model_not_found",
            meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": model_name},
        )
    # 准入各拒绝出口共用的打点维度（模型名已知后统一带 alias）
    reject_meta = {"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": model_name}
    try:
        await authorize(runtime, db, ctx, entry)
    except AuthorizationError as e:
        code = (
            "model_not_allowed"
            if "not allowed" in e.reason
            else ("model_not_published" if "not published" in e.reason else "permission_denied")
        )
        raise HandledError(
            error_response(protocol, 403, e.reason, "permission_error", code),
            reject_reason=code,
            meta=reject_meta,
        )

    # 鉴权、路由和授权回源只读库，结果都是值对象。预扣另开事务，先归还查询连接，
    # 否则并发冷启动时所有请求都可能持有一个连接再等第二个。
    await db.rollback()

    caller = Caller(ctx.key_id, ctx.tenant_id, entry.route_id, operation)
    delay = runtime.selector.health.rejection_delay(caller)
    if delay:
        response = error_response(
            protocol, 429, "too many rejected requests", "rate_limit_error", "rate_limit_exceeded"
        )
        response.headers["Retry-After"] = str(delay)
        raise HandledError(response, reject_reason="rate_limited", meta=reject_meta)

    # 输入 token 预估计算一次，限流占位 / 配额判定 / 预扣估算共用（CJK 等按 1 token 高估）
    est_prompt = estimate_prompt_tokens(payload, operation)
    # 输出 token 预留：客户端用 max_tokens 限定输出上限时一并预留，与 settle 记全量
    # （input+output）口径对齐；未限定则输出不可预知，仅按输入预留（估值的固有上限）
    est_output = _extract_max_tokens(payload) or 0

    # TPM/配额分别以 Redis INCRBY 占位后判定；各计数器原子，多维度间尽力回滚。
    # 占位后的失败（限流/配额被拒在各自内部回滚；余额不足/预扣故障走 except 统一
    # 归还）都不消耗档位；结算侧 settle_usage 归还占位（净额 = 真实用量）。
    reserved = ReservedUsage(request_id=request_id)
    try:
        try:
            await RateLimiter(redis).check(
                key_id=ctx.key_id,
                rpm_limit=ctx.rpm_limit,
                tpm_limit=ctx.tpm_limit,
                est_tokens=est_prompt,
                reserve=reserved,
            )
        except RateLimitError as e:
            raise HandledError(
                error_response(protocol, 429, str(e), "rate_limit_error", "rate_limit_exceeded"),
                reject_reason="rate_limited",
                meta=reject_meta,
            )
        if ctx.total_token_quota is not None or model_name in ctx.model_token_quotas:
            try:
                await QuotaCounters(redis).precheck(
                    key_id=ctx.key_id,
                    model=model_name,
                    estimated_tokens=est_prompt + est_output,
                    total_token_quota=ctx.total_token_quota,
                    model_token_quota=ctx.model_token_quotas.get(model_name),
                    model_global_quota=None,
                    reserve=reserved,
                )
            except QuotaExceededError as e:
                raise HandledError(
                    error_response(protocol, 429, e.reason, "rate_limit_error", "insufficient_quota"),
                    reject_reason="quota",
                    meta=reject_meta,
                )
    except BaseException:
        await reserved.release(redis)
        raise

    # 余额预扣（钱）：准入最后一级；平台 Key 也出 guard（鉴权快照有上限才进
    # Key 预算冻结，不触钱包），租户 Key 零成本（未配定价）返回 None guard
    est_cost = estimate_cost(entry, operation, payload, est_prompt=est_prompt)
    held: HeldReservation | None = None
    try:
        if runtime.billing is not None:
            try:
                held = await runtime.billing.hold(ctx, entry, est_cost, request_id=request_id)
            except (InsufficientBalance, KeyBudgetExceeded) as e:
                raise HandledError(
                    error_response(protocol, 402, str(e), "insufficient_quota", "insufficient_quota"),
                    reject_reason="insufficient_balance",
                    meta=reject_meta,
                )
            except Exception as e:
                log.exception("billing hold failed (key=%s)", ctx.key_id)
                raise HandledError(
                    error_response(
                        protocol, 503, "billing temporarily unavailable", "server_error", "billing_unavailable"
                    ),
                    reject_reason="billing_unavailable",
                    meta=reject_meta,
                ) from e
    except BaseException:
        await reserved.release(redis)
        raise
    return ctx, entry, held, reserved


async def settle_usage(
    redis,
    ctx: ApiKeyContext,
    model: str,
    usage: dict | None,
    reserved: ReservedUsage | None = None,
) -> None:
    """usage 落账：TPM 回填 + 三档配额计数（失败不阻断已产出响应）。

    ``reserved`` 是准入期的 TPM/配额占位：全量加真实用量后归还占位（净额 =
    真实用量）；usage 缺失（未触达上游即终局）也要归还，占位不能悬空。
    """
    if not usage:
        if reserved is not None:
            await reserved.release(redis)
        return
    total = usage.get("total_tokens")
    if total is None:
        # 与 usage_totals 的口径差异是有意的：此处 input-first——anthropic 规范化后
        # prompt_tokens 含缓存读写、input_tokens 是未缓存部分，TPM/配额按未缓存
        # 输入计；落账/指标的 usage_totals 走 prompt-first（展示与计量用全量）
        inp = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
        out = usage.get("output_tokens") or usage.get("completion_tokens") or 0
        total = inp + out
    if total <= 0:
        if reserved is not None:
            await reserved.release(redis)
        return
    prepaid = reserved if reserved is not None and reserved.reserved_any else None
    if prepaid is not None:
        prepaid.begin_settlement()
    try:
        await write_usage_counters(redis, key_id=ctx.key_id, model=model, tokens=total, combine=prepaid is None)
        if prepaid is not None:
            # 多档预占逐条归还，中途取消会让外层清理重复扣减已归还的档位。
            await finish_cleanup(prepaid.settle(redis))
    except asyncio.CancelledError:
        if reserved is not None and reserved.reserved_any:
            log.critical(
                "usage settle cancelled (request_id=%s key=%s model=%s tokens=%s reserved=%s)",
                reserved.request_id,
                ctx.key_id,
                model,
                total,
                reserved.entries,
            )
        raise
    except Exception:
        log.critical(
            "usage settle failed (request_id=%s key=%s model=%s tokens=%s reserved=%s)",
            reserved.request_id if reserved is not None else None,
            ctx.key_id,
            model,
            total,
            reserved.entries if reserved is not None else [],
            exc_info=True,
        )


def spawn_log(runtime, record: RequestLogRecord) -> None:
    """fire-and-forget 计量行落账（先块后行，块失败计量不丢）。

    task 存入 runtime 集合防 GC（无强引用的 task 可能被中途回收）；
    回调里自移除并吞掉异常（记账失败只留日志）。
    """
    if runtime.logger is None:
        return
    task = asyncio.create_task(runtime.logger.log(record, db=runtime.log_db))
    runtime.log_tasks.add(task)
    task.add_done_callback(runtime.log_tasks.discard)


def _elapsed_ms(start: float) -> int:
    """单调时钟起点的端到端耗时（毫秒），钳非负（时钟回调兜底）。"""
    return max(0, int((time.monotonic() - start) * 1000))


def _is_streaming_response(result) -> bool:
    """转发结果是否为流式响应（StreamingResponse 返回 ≠ 流已结束）。"""
    from starlette.responses import StreamingResponse

    return isinstance(result, StreamingResponse)


class _StreamCloseGuard(StreamingResponse):
    """首帧已由适配器读出，直接在当前任务发送，同时保留断连监听和结算兜底。"""

    _finalize: Callable[[], Coroutine[Any, Any, None]] | None = None
    _upstream: object | None = None
    _attempt: Attempt | None = None
    stream_exited: dict[str, bool]

    async def _stream_until_disconnect(self, receive, send):
        # Uvicorn 使用 ASGI 2.3。Starlette 默认另起任务发响应，突发请求会让
        # 首帧重新排到就绪队列末尾。把监听放入子任务，任意一侧结束即取消另一侧。
        try:
            async with anyio.create_task_group() as group:

                async def listen():
                    try:
                        await self.listen_for_disconnect(receive)
                    finally:
                        group.cancel_scope.cancel()

                group.start_soon(listen)
                await self.stream_response(send)
                group.cancel_scope.cancel()
        except BaseExceptionGroup as errors:
            # 与 Starlette 一致，单个收发异常保留原类型，多个并发异常一起传递。
            if len(errors.exceptions) != 1:
                raise
            raise errors.exceptions[0] from None

    async def __call__(self, scope, receive, send):
        try:
            version = tuple(map(int, scope.get("asgi", {}).get("spec_version", "2.0").split(".")))
            if scope["type"] != "http" or version >= (2, 4):
                await super().__call__(scope, receive, send)
            else:
                await self._stream_until_disconnect(receive, send)
                if self.background is not None:
                    await self.background()
        finally:
            if self._attempt is not None:
                self._attempt.release()
            if self._finalize is not None:
                await finish_cleanup(self._finalize())


def _attach_stream_close(
    response, held, reserved, redis, operation: str, request_id: str, stream_exited: dict, on_exit=None
) -> None:
    """资金兜底按实例挂载。正常结算后 close/release 幂等，在途计数只释放一次。"""

    body, upstream = response.body_iterator, response._upstream

    async def finalize():
        # 发送被取消时主动关闭 body，已产出的部分先走 _stream_body 的 finally。
        try:
            await body.aclose()
            if not stream_exited["exited"]:
                # 响应头发送失败，生成器未启动，已读首帧的上游仍需显式关闭。
                close = getattr(upstream, "aclose", None)
                if close is not None:
                    await close()
        except Exception:
            log.exception("stream iterator close failed (request_id=%s)", request_id)
        if held is not None:
            try:
                await held.close(request_id=request_id, meta={"operation": operation})
            except Exception:
                log.exception("stream billing close failed (request_id=%s)", request_id)
        if reserved is not None:
            try:
                await reserved.release(redis)
            except Exception:
                log.exception("stream reserved usage release failed (request_id=%s)", request_id)
        if not stream_exited["exited"]:
            stream_exited["exited"] = True
            proxy_metrics.exit_request()
        if on_exit is not None:
            on_exit()

    response._finalize = finalize


def _billing_meta(target: RouteTarget | None, operation: str, protocol: str, usage: dict | None) -> dict:
    meta: dict = {"operation": operation, "protocol": protocol}
    if target is not None:
        meta["served_model"] = target.served_model
    if usage:
        if operation in IMAGE_OPERATIONS and usage.get("image_sizes"):
            meta["image_sizes"] = usage["image_sizes"]
        meta["prompt_tokens"] = usage.get("prompt_tokens") or usage.get("input_tokens")
        meta["completion_tokens"] = usage.get("completion_tokens") or usage.get("output_tokens")
    return meta


async def _settle_billing(held, entry, target, adapter, usage, operation, request_id) -> None:
    """结算（多退少补）；失败不阻断已产出响应，保留冻结供对账。"""
    if held is None:
        return
    actual_cost = compute_cost(entry, operation, usage)
    meta = _billing_meta(target, operation, adapter.protocol, usage)
    try:
        await held.settle(actual_cost, request_id=request_id, meta=meta)
    except Exception:
        log.critical(
            "billing settle failed; frozen reservation needs reconciliation (request_id=%s key=%s tenant=%s route=%s actual=%s)",
            request_id,
            held._ctx.key_id,
            held._ctx.tenant_id,
            entry.name,
            actual_cost,
            exc_info=True,
        )
        # 上游已产出：不能在数据库结算异常时把全部预扣免费退回。


async def _release_if_unsettled(
    held, reserved, redis, entry, operation, adapter, request_id, *, streaming=False
) -> None:
    """guard 未闭环则全额解冻 + 归还 TPM/配额占位（未预扣/已结算为 no-op）；失败不阻断错误响应。"""
    if reserved is not None and not streaming:
        try:
            await reserved.release(redis)
        except Exception:
            log.exception("reserved usage release failed (route=%s)", entry.name)
    if held is None:
        return
    try:
        await held.release(
            request_id=request_id,
            meta=_billing_meta(None, operation, adapter.protocol, None),
        )
    except Exception:
        log.exception("billing release failed (route=%s)", entry.name)


def build_record(
    ctx: ApiKeyContext | None,
    entry: RouteEntry | None,
    target: RouteTarget | None,
    operation: str,
    protocol: str,
    *,
    status: str = "success",
    http_status: int | None = 200,
    usage: dict | None = None,
    usage_estimated: bool = False,
    request_payload=None,
    response_payload=None,
    error_message: str | None = None,
    error_detail: str | None = None,
    latency_ms: int | None = None,
    ttft_ms: int | None = None,
    finish_reason: str | None = None,
    request_id: str | None = None,
    retry_count: int = 0,
    api_key_id: int | None = None,
    tenant_id: int | None = None,
    model_alias: str | None = None,
    route_reason: str | None = None,
) -> RequestLogRecord:
    """组装一次调用的记账输入（费用经 compute_cost 统一计价）。

    ctx/entry 允许 None（准入拒绝路径：401 无 Key 上下文、选路前无 entry），
    此时 api_key_id/tenant_id/model_alias 走显式入参（拒绝时刻已知的部分值）。
    """
    cost = compute_cost(entry, operation, usage) if entry is not None else None
    # 多模态计量列的推导收在 pricing（计费与计量同源），管道不持图档/秒数知识
    stt_seconds, image_count, image_size_tier, image_size = metering_columns(entry, usage)
    if operation in IMAGE_OPERATIONS and usage and "" in usage.get("image_sizes", {}):
        usage_estimated = True
    return RequestLogRecord(
        request_id=request_id or uuid.uuid4().hex,
        api_key_id=(ctx.key_id if ctx is not None else api_key_id),
        tenant_id=(ctx.tenant_id if ctx is not None else tenant_id),
        model_alias=(entry.name if entry is not None else (model_alias or "")),
        served_model=target.served_model if target else None,
        operation=operation,
        protocol=protocol,
        engine=target.engine_type if target else None,
        upstream_type=target.upstream_type if target else None,
        provider_name=target.provider_name if target else None,
        endpoint_id=target.endpoint_id if target else None,
        route_reason=route_reason,
        retry_count=retry_count,
        usage=usage,
        usage_estimated=usage_estimated,
        cost=cost,
        latency_ms=latency_ms,
        ttft_ms=ttft_ms,
        finish_reason=finish_reason,
        status=status,
        http_status=http_status,
        request_payload=request_payload,
        response_payload=response_payload,
        error_message=error_message,
        error_detail=error_detail,
        stt_seconds=stt_seconds,
        image_count=image_count,
        image_size_tier=image_size_tier,
        image_size=image_size,
    )


def maintenance_reject(
    maintenance: MaintenanceState, ctx: ApiKeyContext, *, protocol: str = "openai"
) -> JSONResponse | None:
    """维护模式下租户 Key 的拒绝响应（单一判定口径，推理管道与 /v1/models 共用）。

    - 未开维护 / 平台直发 Key（tenant_id=None）→ None（放行）；
    - 命中 → 503 错误体（信封按调用方协议），message 为维护文案。
    """
    if not maintenance.enabled or ctx.tenant_id is None:
        return None
    return error_response(protocol, 503, maintenance.message, "service_unavailable", "maintenance")


def reject_response(
    meta: dict | None,
    operation: str,
    response: JSONResponse,
    reject_reason: str,
) -> JSONResponse:
    """拒绝出口：打拒绝指标点，返回既定错误响应。

    拒绝（401/400/404/403/429/402/503）**不写 request_log**——拒绝发生在选路
    之前，行缺模型/Key/用量等关键字段，硬塞进调用日志列表只会污染数据；且无
    鉴权的 401 可被外部无限刷，落库等于给攻击者一个免费写放大通道。拒绝的
    观测走两条路：指标（llmpod_proxy_rejects_total，按原因/维度聚合，中央
    scraper 收敛为 5min 一批）与 API 网关访问日志（uvicorn/nginx access log）。
    request_log 只记「真实触达上游」的请求（success/error/interrupted）。
    """
    meta = meta or {}
    proxy_metrics.record_reject(reject_reason, {**meta_to_labels(meta), "operation": operation})
    return response


def meta_to_labels(meta: dict) -> dict:
    """拒绝 meta（key_id/tenant_id/model_alias）→ 指标标签（选路后维度留空）。"""
    return {
        "tenant_id": meta.get("tenant_id"),
        "api_key_id": meta.get("key_id"),
        "model_alias": meta.get("model_alias"),
        "endpoint_id": None,
        "deployment_id": None,
        "engine": None,
        "upstream_type": None,
    }


async def handle_inference_request(runtime, request: Request, db, redis, *, operation: str, get_client):
    """推理请求对外入口（JSON 入站）：生成请求编号，出口统一盖请求 ID 响应头。

    所有 /v1/* 推理路由的成功 / 流式 / 错误信封 / 准入拒绝 / 请求体非法即拒
    响应都从这里返回，编号在进入管道前生成，人人有份。终端用户报障时贴这个
    号，平台即可反查调用日志、钱包流水与冻结单；拒绝路径不落计量行，客户端
    手里的号是它与访问日志之间唯一的对账线索。

    头名按客户端协议跟随官方惯例（同一值并排）：OpenAI 系认 ``x-request-id``，
    Anthropic 系认 ``request-id``（官方无 x- 前缀，SDK 报错提示让用户抓的就是
    它）——两边用户各自按官方习惯都能拿到号。
    """
    request_id = uuid.uuid4().hex
    response = await _handle_inference_request(
        runtime, request, db, redis, operation=operation, get_client=get_client, request_id=request_id
    )
    _stamp_request_id(response, operation, request_id)
    return response


async def handle_multipart_inference_request(runtime, request: Request, db, redis, *, operation: str, get_client):
    """推理请求对外入口（multipart 入站：transcriptions / translations / images edits）。

    与 JSON 入口同管道，只有入站读取一步不同：表单解析出「字段集 + 文件件」，
    字段集顶替 JSON body 的位置（鉴权用的 model 名、计费用的 stream/n/size
    都在字段里），文件件随转发一路传到适配器。multipart 请求体的落账快照由
    ``multipart_in.form_loggable`` 生成（文件只记元信息，原件不进 BodyStore）。
    """
    return await _multipart_entry(runtime, request, db, redis, operation=operation, get_client=get_client)


async def handle_images_edits_request(runtime, request: Request, db, redis, *, operation: str, get_client):
    """图片编辑对外入口：按 Content-Type 收 multipart 或 JSON 两种入站形态。

    multipart（``image`` / ``image[]`` + prompt + mask）与官方 SDK 默认路径，
    走 ``_multipart_entry`` 原路。JSON（官方 ``EditImageBodyJsonParam``）：
    ``images`` 数组每项是图片引用对象或裸字符串——data URL 物化成文件件、
    远程 http(s) URL 在部署开关（``images_url_reference_enabled``，配
    ``images_url_allowlist`` 域名白名单）打开时转引擎表单 ``url``/``url[]``
    字段由引擎侧取图（vLLM-Omni 原生支持，网关不代下载——引擎的取图实现
    不挑地址，开关默认关由部署方自担外访风险）。file_id 恒不支持（Files API
    拍板不建）。
    """
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type == "application/json":
        return await _images_edits_json_entry(runtime, request, db, redis, operation=operation, get_client=get_client)
    return await _multipart_entry(runtime, request, db, redis, operation=operation, get_client=get_client)


async def _images_edits_json_entry(runtime, request: Request, db, redis, *, operation: str, get_client):
    """JSON 形态的图片编辑入口：物化 data URL → (字段集, 文件件) 后进 multipart 管道。"""
    request_id = uuid.uuid4().hex
    adapter: ProtocolAdapter = ADAPTERS[operation]
    try:
        body = await read_json_bounded(request, settings.proxy_max_image_edit_body_bytes)
    except BodyTooLargeError as e:
        return _stamp_request_id(
            reject_response(
                None,
                operation,
                error_response(adapter.protocol, 413, str(e), "invalid_request_error", "body_too_large"),
                "body_too_large",
            ),
            operation,
            request_id,
        )
    except ValueError:
        return _stamp_request_id(
            reject_response(
                None,
                operation,
                error_response(adapter.protocol, 400, "invalid json body", "invalid_request_error", "invalid_json"),
                "invalid_json",
            ),
            operation,
            request_id,
        )
    if not isinstance(body, dict):
        return _stamp_request_id(
            reject_response(
                None,
                operation,
                error_response(
                    adapter.protocol, 400, "request body must be a json object", "invalid_request_error", "invalid_body"
                ),
                "invalid_body",
            ),
            operation,
            request_id,
        )
    fields: dict[str, object] = {}
    files: list[UploadPart] = []
    # 远程 URL 引用（images[].image_url 为 http(s) 地址）：开部署开关时转成
    # 引擎表单的 url/url[] 字段由引擎侧取图（vLLM-Omni 编辑端点原生支持，
    # 网关不代下载）；关着时与 file_id 一样 400。mask 无引擎侧 URL 形态
    # （只收文件件），URL 引用恒拒
    url_refs: list[str] = []
    url_field_is_array = False
    for key, value in body.items():
        # 官方 JSON 的图片数组叫 images（EditImageBodyJsonParam）；官方 SDK
        # 示例与老客户端也用 image 裸字符串——两种键名都收。数组物化成
        # image[] 文件件（上游靠方括号区分文件数组），单值物化成 image。
        # mask 同为图片引用（官方单值形态），物化成 mask 文件件
        if key in ("images", "image"):
            refs = value if isinstance(value, list) else [value]
            field_name = "image[]" if isinstance(value, list) else "image"
            url_field_is_array = url_field_is_array or isinstance(value, list)
            for ref in refs:
                if _image_ref_kind(ref) == "url":
                    url_refs.append(ref["image_url"] if isinstance(ref, dict) else ref)
                    continue
                try:
                    files.append(_image_ref_to_part(ref, field_name))
                except _ImageRefError as e:
                    return _reject_image_ref(operation, e, request_id)
        elif key in ("url", "url[]"):
            # JSON 只接受 image/images，避免与物化出的引擎表单字段冲突。
            return _reject_image_ref(
                operation, _ImageRefError("请通过 images 提供图片引用", "unsupported_image_ref"), request_id
            )
        elif key == "mask":
            if _image_ref_kind(value) == "url":
                return _reject_image_ref(
                    operation,
                    _ImageRefError("mask 仅支持 base64 data URL（引擎 mask 只收文件件）", "unsupported_image_ref"),
                    request_id,
                )
            try:
                files.append(_image_ref_to_part(value, "mask"))
            except _ImageRefError as e:
                return _reject_image_ref(operation, e, request_id)
        elif value is None:
            continue
        elif isinstance(value, (str, int, float, bool)):
            # 标量字段降级为表单字段（bool 出 true/false、数字出十进制串，
            # 由 multipart_args 交给 httpx 按表单惯例渲染）
            fields[key] = value
        else:
            return _stamp_request_id(
                reject_response(
                    None,
                    operation,
                    error_response(
                        adapter.protocol,
                        400,
                        f"unsupported json field type for {key!r}",
                        "invalid_request_error",
                        "invalid_field",
                    ),
                    "invalid_field",
                ),
                operation,
                request_id,
            )
    if url_refs:
        if url_field_is_array or len(url_refs) > 1:
            fields["url[]"] = url_refs
        else:
            fields["url"] = url_refs[0]
    if not files and not url_refs:
        return _stamp_request_id(
            reject_response(
                None,
                operation,
                error_response(
                    adapter.protocol, 400, "missing images to edit", "invalid_request_error", "missing_images"
                ),
                "missing_images",
            ),
            operation,
            request_id,
        )
    return await _multipart_entry(
        runtime,
        request,
        db,
        redis,
        operation=operation,
        get_client=get_client,
        request_id=request_id,
        payload=fields,
        files=files,
    )


class _ImageRefError(Exception):
    """图片引用形态不受支持（携带对外 message 与错误码）。"""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.message = message
        self.code = code


def _reject_image_ref(operation: str, e: _ImageRefError, request_id: str):
    """图片编辑的引用拒绝出口。"""
    return _stamp_request_id(
        reject_response(
            None,
            operation,
            error_response("openai", 400, e.message, "invalid_request_error", e.code),
            e.code,
        ),
        operation,
        request_id,
    )


# data URL 的 mime → 文件扩展名（物化文件件取名用；上游普遍按魔数识别，
# 文件名只是元信息）
_DATA_URL_IMAGE_EXTS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
}


def _image_ref_kind(ref) -> str:
    """官方图片引用形态判定：``data``（data URL）/ ``url``（远程 http(s)）/
    ``other``（file_id、畸形）。``{"image_url": ...}`` 对象与裸字符串同判。"""
    value = ref.get("image_url") if isinstance(ref, dict) else ref
    if not isinstance(value, str):
        return "other"
    if value.startswith("data:"):
        return "data"
    if value.startswith("http://") or value.startswith("https://"):
        return "url"
    return "other"


def _validate_image_urls(fields: dict, files: list[UploadPart]) -> None:
    """对 JSON 物化和原生表单最终发往引擎的所有 URL 执行同一策略。"""
    if any(f.field_name in ("url", "url[]") for f in files):
        raise _ImageRefError("图片 URL 必须是文本字段", "unsupported_image_ref")
    allowlist = settings.images_url_allowlist
    domains = [entry.strip().lower() for entry in allowlist.split(",") if entry.strip()]
    for key in ("url", "url[]"):
        if key not in fields:
            continue
        if not settings.images_url_reference_enabled:
            raise _ImageRefError("远程 URL 图片引用未启用（images_url_reference_enabled）", "unsupported_image_ref")
        values = fields[key]
        if not isinstance(values, list):
            values = [values]
        for ref in values:
            try:
                parts = urlsplit(ref)
                host = parts.hostname
                # 与引擎使用的 HTTP 客户端交叉校验主机，拒绝歧义地址。
                url = httpx.URL(ref)
            except (ValueError, httpx.InvalidURL) as exc:
                raise _ImageRefError("图片 URL 格式错误", "unsupported_image_ref") from exc
            if (
                not host
                or parts.scheme not in ("http", "https")
                or parts.username is not None
                or "\\" in ref
                or url.host.lower() != host.lower()
            ):
                raise _ImageRefError("图片 URL 格式错误", "unsupported_image_ref")
            if allowlist and not any(host == domain or host.endswith("." + domain) for domain in domains):
                raise _ImageRefError("远程 URL 主机不在域名白名单内", "unsupported_image_ref")


def _image_ref_to_part(item, field_name: str) -> UploadPart:
    """官方图片引用形态 → 文件件（data URL 物化）；不支持的形态抛 _ImageRefError。

    只认 data URL（``data:<mime>;base64,<payload>`` 裸字符串或 ``{"image_url": ...}``
    对象包着）；远程 URL 在入口按开关分流（见 _images_edits_json_entry），
    到这里的非 data 形态即 file_id / 畸形——拒。
    """
    ref = item.get("image_url") if isinstance(item, dict) else item
    if not isinstance(ref, str) or not ref.startswith("data:"):
        raise _ImageRefError(
            "图片引用只支持 base64 data URL 内嵌形态（file_id 不支持；远程 URL 需部署开启）",
            "unsupported_image_ref",
        )
    # data URL: data:[<mime>][;base64],<payload>——官方图片接口只用 base64 形态
    header, _, payload = ref[5:].partition(",")
    if ";base64" not in header:
        raise _ImageRefError("data URL 须为 base64 形态（data:<类型>;base64,<数据>）", "unsupported_image_ref")
    try:
        data = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        raise _ImageRefError("base64 数据解码失败", "invalid_base64") from None
    if not data:
        raise _ImageRefError("base64 数据为空", "invalid_base64")
    mime = header.split(";")[0] or "application/octet-stream"
    ext = _DATA_URL_IMAGE_EXTS.get(mime, "bin")
    return UploadPart(field_name=field_name, filename=f"{field_name.rstrip('[]')}.{ext}", content_type=mime, data=data)


async def _multipart_entry(
    runtime,
    request: Request,
    db,
    redis,
    *,
    operation: str,
    get_client,
    request_id: str | None = None,
    payload: dict | None = None,
    files: list[UploadPart] | None = None,
):
    """multipart 管道入口（表单解析可由调用方代劳：JSON 形态的图片编辑
    物化出字段集与文件件后从本函数进入，与表单入站同一条路）。"""
    if request_id is None:
        request_id = uuid.uuid4().hex
    adapter: ProtocolAdapter = ADAPTERS[operation]
    if payload is not None:
        # 调用方已物化好（JSON 形态的图片编辑）：跳过表单解析，直接进管道
        fields = payload
        files = files or []
    else:
        # 大小上限的预判与流式累计都在 read_multipart 内（Content-Length 预判 +
        # 累计撞限都抛 too_large 的 FormReadError），这里只按出参映射出 413/400
        try:
            cap = (
                settings.proxy_max_image_edit_body_bytes
                if operation == OPENAI_IMAGES_EDITS
                else settings.proxy_max_audio_body_bytes
            )
            fields, files = await read_multipart(request, cap)
        except FormReadError as e:
            status, code = form_reject_parts(e)
            return _stamp_request_id(
                reject_response(
                    None,
                    operation,
                    error_response(adapter.protocol, status, str(e), "invalid_request_error", code),
                    code,
                ),
                operation,
                request_id,
            )
    if operation == OPENAI_IMAGES_EDITS:
        try:
            _validate_image_urls(fields, files)
        except _ImageRefError as exc:
            return _reject_image_ref(operation, exc, request_id)
    if operation in TRANSCRIPTION_OPERATIONS:
        if "file" in fields or sum(f.field_name == "file" for f in files) != 1:
            return _stamp_request_id(
                reject_response(
                    None,
                    operation,
                    error_response(
                        adapter.protocol,
                        400,
                        "expected exactly one audio file",
                        "invalid_request_error",
                        "invalid_file",
                    ),
                    "invalid_file",
                ),
                operation,
                request_id,
            )
    if not fields.get("model"):
        return _stamp_request_id(
            reject_response(
                None,
                operation,
                error_response(adapter.protocol, 400, "missing model", "invalid_request_error", "missing_model"),
                "missing_model",
            ),
            operation,
            request_id,
        )
    response = await _handle_inference_request(
        runtime,
        request,
        db,
        redis,
        operation=operation,
        get_client=get_client,
        request_id=request_id,
        payload=fields,
        files=files,
    )
    _stamp_request_id(response, operation, request_id)
    return response


def _stamp_request_id(response, operation: str, request_id: str):
    """出口统一盖请求 ID 响应头（头名按协议跟随官方惯例）。"""
    response.headers["x-request-id"] = request_id
    if operation.startswith("anthropic."):
        # 值与内部 request_id 严格同值（不加官方样式的 req_ 前缀）：报障贴来的号
        # 必须能原样命中计量行/钱包流水/冻结单，格式像不像官方是次要的
        response.headers["request-id"] = request_id
    return response


async def _handle_inference_request(
    runtime,
    request: Request,
    db,
    redis,
    *,
    operation: str,
    get_client,
    request_id: str,
    payload: dict | None = None,
    files: list[UploadPart] | None = None,
):
    """处理一次推理请求：准入 → 协议过滤 → 选择器 → failover 转发 → 整形 → 结算/记账。

    ``payload`` / ``files`` 由 multipart 入口预解析后传入；JSON 入口不传（本
    函数自行读取解析，见下方 body 读取分支）。

    资金不变量由 hold guard 承担：admit 之后的一切异常路径（含 forward 抛出
    upstream_errors 之外的意外异常）统一走 finally 释放未结算的预扣——不依赖
    各出口各自记得调退款。正常产出响应（含流式）由结算多退少补闭环。
    """
    adapter: ProtocolAdapter = ADAPTERS[operation]
    if payload is None:
        try:
            body = await read_json_bounded(request, settings.proxy_max_body_bytes)
        except (BodyTooLargeError, ValueError) as e:
            detail = str(e) if isinstance(e, BodyTooLargeError) else "invalid json body"
            code = "body_too_large" if isinstance(e, BodyTooLargeError) else "invalid_json"
            return reject_response(
                None,
                operation,
                error_response(
                    adapter.protocol,
                    413 if isinstance(e, BodyTooLargeError) else 400,
                    detail,
                    "invalid_request_error",
                    code,
                ),
                code,
            )
        if not isinstance(body, dict):
            return reject_response(
                None,
                operation,
                error_response(
                    adapter.protocol, 400, "request body must be a json object", "invalid_request_error", "invalid_body"
                ),
                "invalid_body",
            )
    else:
        # multipart 入站：字段集当管道 body 用（model/stream/n/size 都在字段里），
        # 文件元信息挂 ``__files`` 键供落账展示（原件不进 BodyStore；适配器重建
        # 上游表单时跳过 ``__`` 前缀键，见 protocol.base.multipart_args）
        # 大文件解析可能需要逐帧扫描，避免阻塞并发请求。
        if operation in TRANSCRIPTION_OPERATIONS and any(len(f.data) > 512 * 1024 for f in files or []):
            body = await asyncio.to_thread(form_loggable, payload, files or [])
        else:
            body = form_loggable(payload, files or [], parse_audio=operation in TRANSCRIPTION_OPERATIONS)
    if operation == OPENAI_AUDIO_SPEECH and has_local_audio_reference(body):
        return reject_response(
            None,
            operation,
            error_response(
                adapter.protocol,
                400,
                "local audio references are not allowed",
                "invalid_request_error",
                "invalid_audio_ref",
            ),
            "invalid_audio_ref",
        )
    if operation in IMAGE_OPERATIONS and body.get("n") is not None:
        count = parse_image_count(body["n"])
        if count is None:
            return reject_response(
                None,
                operation,
                error_response(
                    adapter.protocol, 400, "n must be a positive integer", "invalid_request_error", "invalid_n"
                ),
                "invalid_n",
            )
        body["n"] = count
    start = time.monotonic()
    proxy_metrics.enter_request()
    _forward_result = None
    # 在途请求登记（hold reaper 的跳过集）：崩溃恢复后对悬空冻结做 TTL 回收时，
    # 本进程仍在处理的请求不受影响（其 hold 可能超 TTL 但仍活跃）
    runtime.active_request_ids.add(request_id)
    try:
        try:
            ctx, entry, held, reserved = await admit_inference_request(
                runtime, request, db, redis, operation=operation, payload=body, request_id=request_id
            )
        except HandledError as e:
            if e.reject_reason is None:
                return e.response
            return reject_response(e.meta, operation, e.response, e.reject_reason)
        try:
            # 落账体先按客户端原值：若 speech 换音色名，转发体改副本、log_body
            # 保持原样（引擎唯一名「永不示出」，不能进 BodyStore 请求块——
            # 租户侧日志详情可读请求体）
            log_body = body
            if operation == OPENAI_AUDIO_SPEECH:
                # TTS 音色三级解析（本 Key 展示名 → 平台 id → 预置音色透传）：
                # ``voice`` 主键 / ``speaker`` 别名 / dict 形态三条路都要过解析
                # （只认 str 的 voice 会留下携带引擎真名直通上游的绕过口），命中
                # 映射换引擎唯一名；归属不符/形状拒收走拒绝出口（未触达上游不落
                # 账；预扣已建，拒绝随 return 走本层 finally 的 release 退款）
                voice_arg = None
                try:
                    voice_arg = speech_voice_argument(body)
                    if voice_arg is not None:
                        try:
                            resolved = await resolve_voice(db, ctx.key_id, voice_arg)
                        finally:
                            # 缓存未命中会另开读事务。成功转发和拒绝退款都需要先释放连接。
                            await db.rollback()
                        if resolved is not None:
                            # 只收窄本请求的候选集，首次选择与 failover 共用，快照不变。
                            targets = tuple(t for t in entry.targets if resolved.available_on(t))
                            entry = replace(entry, targets=targets)
                            voice_arg = resolved.engine_name
                        forward_body = {**body, "voice": voice_arg}
                        forward_body.pop("speaker", None)
                        body = forward_body
                except VoiceError as e:
                    return reject_response(
                        {"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": entry.name},
                        operation,
                        error_response(adapter.protocol, 404, str(e), "invalid_request_error", "voice_not_found"),
                        "voice_not_found",
                    )
            _forward_result = await _forward_with_failover(
                runtime,
                redis,
                ctx,
                entry,
                held,
                reserved,
                adapter,
                body,
                operation,
                request_id,
                start,
                get_client,
                collect_passthrough_headers(request.headers),
                files=files,
                log_body=log_body,
            )
            return _forward_result
        finally:
            # 未结算（音色解析拒绝 / 转发抛意外异常 / respond 抛错）→ 兜底退款 + 归还占位；流式已
            # mark_streaming，release 为 no-op（结算由生成器 finally 闭环）
            await _release_if_unsettled(
                held,
                reserved,
                redis,
                entry,
                operation,
                adapter,
                request_id,
                streaming=_is_streaming_response(_forward_result),
            )
    finally:
        # 非流式在此释放在途计数 + 解除 hold-reaper 跳过登记；流式两者都已移交
        # _StreamCloseGuard 的 finalize（StreamingResponse 对象返回≠流结束，生成器
        # 被丢弃时只有它跑——若在此提前解除，超 TTL 的长流会被 reaper 误回收）
        if not _is_streaming_response(_forward_result):
            runtime.active_request_ids.discard(request_id)
            proxy_metrics.exit_request()
        else:
            # 流式资金兜底：生成器被丢弃未消费时（客户端断连在首帧前 / 中间件丢响应），
            # 其 finally 的 settle/release 都不会执行，mark_streaming 又挡住了 release，
            # 冻结余额会悬空到重启。给响应挂 on-close 钩子：无论流是否被消费，
            # 结束/丢弃时 close() 都会跑——已闭环则 no-op，未闭环则解冻，不双调账。
            _attach_stream_close(
                _forward_result,
                held,
                reserved,
                redis,
                operation,
                request_id,
                stream_exited=getattr(_forward_result, "stream_exited", {"exited": True}),
                on_exit=lambda: runtime.active_request_ids.discard(request_id),
            )


def _upstream_deadline_seconds(operation: str, adapter: ProtocolAdapter, payload: dict) -> float:
    """本次转发的上游墙钟上限（秒）。

    流式：``forward()`` 经 ``eager_stream`` 在**首个事件**返回，故等待它 = 等首字节，
    按 ``upstream_ttfb_timeout`` 收敛——引擎「活着但不回包」（GPU 卡死/死锁）时快速失败，
    而不是挂到 read 空闲上限；首字之后的长间隔由 read_timeout 兜。
    非流式：响应只在生成完毕才回包，首字节与整体不可区分，只能整体限时
    （``upstream_nonstream_timeout``）。

    流式判定经适配器的 ``is_streaming`` 钩子：speech 面的 ``stream_format``
    扩展字段也触发流式分档（omni 语义），multipart 字段集的 ``stream`` 已在
    入站解析时归一为 bool。
    """
    if operation in IMAGE_OPERATIONS:
        return settings.upstream_image_timeout
    return settings.upstream_ttfb_timeout if adapter.is_streaming(payload) else settings.upstream_nonstream_timeout


async def _forward_bounded(
    adapter,
    client,
    target,
    *,
    alias_name: str,
    payload: dict,
    timeout: float,
    passthrough_headers: dict | None = None,
    files: list[UploadPart] | None = None,
):
    """带墙钟上限的转发（见 :func:`_upstream_deadline_seconds`）。

    超时归一成 ``UpstreamDeadlineExceeded``（``httpx.ReadTimeout`` 子类）：走既有的
    upstream_errors → 504 upstream_timeout、失败计量落账三件套，不必给上层再加一条
    异常分支；子类标记让熔断分类能区分「我们的预算耗尽」与「上游真读超时」。
    """
    try:
        return await asyncio.wait_for(
            adapter.forward(
                client,
                target,
                alias_name=alias_name,
                payload=payload,
                passthrough_headers=passthrough_headers,
                files=files,
            ),
            timeout=timeout,
        )
    except asyncio.TimeoutError as e:
        raise UpstreamDeadlineExceeded(
            f"upstream no response within {timeout:.0f}s (stream={adapter.is_streaming(payload)})"
        ) from e


async def _forward_with_failover(
    runtime,
    redis,
    ctx,
    entry,
    held,
    reserved,
    adapter,
    body,
    operation,
    request_id,
    start,
    get_client,
    passthrough_headers,
    files: list[UploadPart] | None = None,
    log_body: dict | None = None,
):
    """协议过滤 → 选择器 → failover 循环 → 整形 → 结算/记账（guard 由调用方兜底）。

    ``body`` 是转发体（speech 已换引擎唯一名）；``log_body`` 是落账体（客户端
    原值，None 时回落 ``body``）——见 ``_handle_inference_request`` 音色解析处。
    """
    if log_body is None:
        log_body = body
    # 首次分流与失败切换共用同一候选池，不跨协议族。
    candidates = _face_candidates(entry, operation)
    if not candidates:
        return reject_response(
            {"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": entry.name},
            operation,
            error_response(
                adapter.protocol,
                503,
                f"no available endpoint for {entry.name!r} ({operation})",
                "service_unavailable",
                "no_available_endpoint",
            ),
            "no_endpoint",
        )

    # 会话前缀边界（内容派生；无会话语义的操作返回 None）+ 亲和作用域（路由名 + 操作，
    # 避免两条路由的端点池在同一个前缀 hash 上互相串味；hash 形状本就按操作分实现，
    # scope 跟面走）。亲和关着时消费侧都不看，不白付哈希开销
    hashes = compute_boundary_hashes(operation, body) if runtime.selector.affinity_enabled else None
    scope = f"{entry.name}:{operation}"

    deadline = time.monotonic() + _upstream_deadline_seconds(operation, adapter, body)
    max_retries = entry.failover_max_retries if entry.failover_enabled else 0
    strict = runtime.cfg.affinity_failover_policy == AffinityFailoverPolicy.STRICT.value
    caller = Caller(ctx.key_id, ctx.tenant_id, entry.route_id, operation)
    tried: frozenset[int] = frozenset()
    last_error: Exception | None = None
    last_target: RouteTarget | None = None
    last_reason: str | None = None
    for index in range(min(1 + max_retries, len(candidates))):
        selection = runtime.selector.select(
            candidates, exclude=tried, hashes=hashes, scope=scope, strict=strict, caller=caller
        )
        if selection is None:
            break
        target = selection.target
        reason = route_reason(retried=index > 0, via_affinity=selection.via_affinity)
        remaining = deadline - time.monotonic()
        if remaining <= 0 and last_error is not None:
            break
        tried = tried | {target.endpoint_id}
        tunneled = target.engine is not None and target.engine.mode == "tunnel"
        # 在线调试可同时选择详细 JSON 和流式，vLLM 只允许整包返回详细分段。
        # 仅调整本次转发，保留原始请求供日志和切换到其他上游时使用。
        payload = body
        if (
            operation in TRANSCRIPTION_OPERATIONS
            and target.deployment_id
            and target.engine_type == "vllm"
            and ctx.tenant_id is None
            and ctx.key_name == PLATFORM_PROXY_KEY_NAME
            and body.get("stream")
            and body.get("response_format") == "verbose_json"
        ):
            payload = {**body, "response_format": "json"}
            payload.pop("timestamp_granularities[]", None)
        probe = runtime.tunnels.probes.get(target.engine) if target.engine else None
        attempt = runtime.selector.health.begin(target, caller, probe=probe)
        handed_to_stream = False
        try:
            client = get_client(target.api_base, target.api_key)
            if tunneled:
                factory = runtime.tunnels.chat_client if operation == OPENAI_CHAT else runtime.tunnels.client
                client = factory(target.engine, client.timeout)
            try:
                result = await _forward_bounded(
                    adapter,
                    client,
                    target,
                    alias_name=entry.name,
                    payload=payload,
                    timeout=remaining,
                    passthrough_headers=passthrough_headers,
                    files=files,
                )
            except adapter.upstream_errors as e:
                _note_failure(runtime, attempt, e, has_backup=entry.failover_enabled and len(candidates) > 1)
                last_error, last_target, last_reason = e, target, reason
                # 已收到 HTTP 响应、读写超时和提交状态未知的 POST 均不重放。
                unsubmitted = isinstance(e, Unavailable) or (
                    not tunneled and isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
                )
                if not unsubmitted or (strict and selection.via_affinity):
                    break
                continue
            finally:
                if tunneled and operation != OPENAI_CHAT:
                    await client.aclose()
            if result.stream is None:
                _note_endpoint_success(runtime, attempt, hashes, scope)
            response = await respond(
                runtime,
                redis,
                ctx,
                entry,
                held,
                reserved,
                target,
                adapter,
                result,
                body,
                operation,
                request_id,
                start,
                retry_count=index,
                route_reason=reason,
                hashes=hashes,
                scope=scope,
                log_body=log_body,
                attempt=attempt,
            )
            handed_to_stream = result.stream is not None
            return response
        finally:
            if not handed_to_stream:
                attempt.release()

    if last_error is None:
        delay = runtime.selector.health.retry_delay(candidates, caller)
        if delay:
            return reject_response(
                {"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": entry.name},
                operation,
                _rate_limited_response(adapter.protocol, delay),
                "rate_limited",
            )
        # 全程没取到目标（候选全冷却 / 全被本轮排除）：从未触达上游，走 rejected 落账
        return reject_response(
            {"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": entry.name},
            operation,
            error_response(
                adapter.protocol,
                503,
                f"no available endpoint for {entry.name!r}",
                "service_unavailable",
                "no_available_endpoint",
            ),
            "no_endpoint",
        )

    # failover 耗尽：真实到过上游的失败也落账（记录最终流向 + 重试次数），
    # 计量行不因上游失败而缺失。
    # 关落账的协议（records_logs=False，如 count_tokens）同样跳过，与成功路径口径一致。
    if adapter.records_logs:
        spawn_log(
            runtime,
            build_record(
                ctx,
                entry,
                last_target,
                operation,
                adapter.protocol,
                status="error",
                http_status=_upstream_status(last_error),
                request_payload=log_body,
                error_message=_upstream_error_message(last_error),
                error_detail=_upstream_error_detail(last_error),
                latency_ms=_elapsed_ms(start),
                request_id=request_id,
                retry_count=len(tried) - 1,
                route_reason=last_reason,
            ),
        )
    proxy_metrics.record_outcome(
        proxy_metrics.outcome_labels(ctx, entry, last_target, operation),
        status="error",
        usage=None,
        latency_ms=_elapsed_ms(start),
        retry_count=len(tried) - 1,
    )
    return upstream_error_response(last_error, adapter.protocol)


async def respond(
    runtime,
    redis,
    ctx,
    entry,
    held,
    reserved,
    target,
    adapter,
    result,
    body,
    operation,
    request_id,
    start,
    *,
    retry_count: int,
    route_reason: str,
    attempt: Attempt | None = None,
    hashes: list[str] | None = None,
    scope: str = "",
    log_body: dict | None = None,
):
    """收尾：流式逐帧转发 + 结束后落账，非流式整形返回 + 落账。

    ``hashes`` / ``scope`` 只为流式路径传递：成功记账（report_success + 亲和改绑）
    延迟到生成器收尾（_stream_body 的 finally）——成功判定标准是「流走完了」，
    不是「响应头拿到了」。
    ``log_body`` 落账体（客户端原值；None 回落 ``body``），见 _forward_with_failover。
    """
    if log_body is None:
        log_body = body
    if result.stream is not None:
        # 结算责任移交流式生成器（其 finally 必结算）：外层 finally 不再兜底退款，
        # 否则生成器被消费前 release 全额退、消费后 settle 再调账 = 双重调账
        if held is not None:
            held.mark_streaming()
        # 在途计数释放的共享标记：_stream_body 的 finally 置 True（正常收尾/断连），
        # 挂到响应实例上供 _attach_stream_close 读取——生成器被丢弃未消费时标记仍为
        # False，guard 才补那次 exit_request（否则正常路径会 double dec，gauge 变负）。
        stream_exited = {"exited": False}
        response = _StreamCloseGuard(
            _stream_body(
                runtime,
                redis,
                ctx,
                entry,
                held,
                reserved,
                target,
                adapter,
                result,
                body,
                operation,
                request_id,
                start,
                retry_count=retry_count,
                route_reason=route_reason,
                hashes=hashes,
                scope=scope,
                stream_exited=stream_exited,
                attempt=attempt,
                log_body=log_body,
            ),
            # SSE 面走事件流惯例；裸音频流（speech 的 stream_format=audio）按上游
            # Content-Type 透传（音频协商值不归一，见 SpeechAdapter._stream_raw_audio）
            media_type=result.stream_media_type or "text/event-stream",
        )
        response._upstream = result.stream
        response._attempt = attempt
        response.stream_exited = stream_exited
        return response
    usage = result.usage
    usage_estimated = False
    if operation == OPENAI_CHAT:
        usage, usage_estimated = complete_chat_usage(usage, body, chat_output_parts(result.body))
    if operation == OPENAI_AUDIO_SPEECH and not usage:
        # 二进制 speech 响应缺 omni 计量头（SGLang-Omni 等不发 vLLM 私有头）：
        # 按请求侧输入文本估 token 兜底（输出段无信号记 0）——透传原则里
        # 「扩展头缺失不使网关失效」的落地；预扣的估算口径与此一致
        usage = {"prompt_tokens": estimate_prompt_tokens(body, operation), "completion_tokens": 0}
        usage_estimated = True
        result.usage = usage
    if operation in TRANSCRIPTION_OPERATIONS:
        usage, usage_estimated = _complete_transcription_usage(usage, body, operation, target)
        result.usage = usage
    await asyncio.gather(
        settle_usage(redis, ctx, entry.name, usage, reserved),
        _settle_billing(held, entry, target, adapter, usage, operation, request_id),
    )
    labels = proxy_metrics.outcome_labels(ctx, entry, target, operation)
    if adapter.records_logs:
        spawn_log(
            runtime,
            build_record(
                ctx,
                entry,
                target,
                operation,
                adapter.protocol,
                usage=usage,
                usage_estimated=usage_estimated,
                request_payload=log_body,
                response_payload=_response_log_payload(result),
                finish_reason=result.finish_reason,
                latency_ms=_elapsed_ms(start),
                request_id=request_id,
                retry_count=retry_count,
                route_reason=route_reason,
            ),
        )
    proxy_metrics.record_outcome(
        labels,
        status="success",
        usage=usage,
        latency_ms=_elapsed_ms(start),
        retry_count=retry_count,
    )
    if result.raw is not None:
        # 二进制/纯文本响应（TTS 音频、images file 模式、STT 纯文本格式）：
        # 字节原样透传，Content-Type / Content-Disposition 随体透传；无 model
        # 字段可回写（响应体与头都没有）
        return Response(content=result.raw, media_type=result.raw_content_type, headers=result.raw_headers)
    return JSONResponse(result.body)


def _response_log_payload(result) -> dict | None:
    """响应体落账形态：JSON 照 body；二进制响应只记元信息（类型 + 字节数）。"""
    if result.raw is not None:
        return {"binary_response": {"content_type": result.raw_content_type, "size": len(result.raw)}}
    return result.body


def _complete_transcription_usage(
    usage: dict | None, body: dict | None, operation: str, target: RouteTarget | None
) -> tuple[dict, bool]:
    """流式和非流式同一口径，原始上报留在 upstream_usage 供对账。"""
    result = dict(usage or {})
    seconds, source = stt_settle_seconds(
        operation, usage, body, local_vllm=bool(target and target.deployment_id and target.engine_type == "vllm")
    )
    if seconds is None:
        result.pop("seconds", None)
    else:
        result["seconds"] = seconds
    result["usage_source"] = source
    return result, source == UsageSource.MEDIA


def _complete_stream_usage(
    usage: dict | None,
    billable_parts: list[str],
    body: dict,
    operation: str,
    status: str,
    target: RouteTarget | None = None,
) -> tuple[dict, bool]:
    """补全流式用量，返回 (usage, 是否使用估算)；中断时部分上报值仅是下界。

    转写/翻译按上游时长或已解析的媒体时长计量。
    """
    if operation in TRANSCRIPTION_OPERATIONS:
        if status != "success":
            # 断流或报错时，只有计量帧而无文本不结算。部分输出只认上游秒数。
            if not billable_parts:
                return {"upstream_usage": (usage or {}).get("upstream_usage")}, False
            return _complete_transcription_usage(usage, None, operation, target)
        return _complete_transcription_usage(usage, body, operation, target)
    if operation in IMAGE_OPERATIONS:
        # 只有适配器确认交付的终图可以结算。预览后断流不得用预扣张数补齐。
        return dict(usage or {}), False
    if operation == OPENAI_CHAT:
        return complete_chat_usage(usage, body, billable_parts, interrupted=status != "success")
    reported = (usage or {}).get("completion_tokens")
    if reported is None:
        reported = (usage or {}).get("output_tokens")
    # 估算只在这几类情形会被采用（成功且上游已报非零 completion 时必然弃用）——
    # 按需拼接扫描，长流不再为弃用值白付一次 O(输出) 的 join
    need_estimate = reported is None or reported == 0 or status != "success"
    estimated = estimate_text_tokens("".join(billable_parts)) if need_estimate else 0
    result = normalize_anthropic_usage(usage) if operation == ANTHROPIC_MESSAGES else dict(usage or {})
    result = result or {}
    used_estimate = False
    if "prompt_tokens" not in result and "input_tokens" not in result:
        result["prompt_tokens"] = estimate_prompt_tokens(body, operation)
        used_estimate = True
    if reported is None or (estimated > reported and (status != "success" or reported == 0)):
        result["completion_tokens"] = max(reported or 0, estimated)
        result.pop("output_tokens", None)
        used_estimate = True
    result["total_tokens"] = (result.get("prompt_tokens") or result.get("input_tokens") or 0) + (
        result.get("completion_tokens") or result.get("output_tokens") or 0
    )
    return result, used_estimate


async def _stream_body(
    runtime,
    redis,
    ctx,
    entry,
    held,
    reserved,
    target,
    adapter,
    result,
    body,
    operation,
    request_id,
    start,
    *,
    retry_count: int,
    route_reason: str,
    attempt: Attempt | None = None,
    hashes: list[str] | None = None,
    scope: str = "",
    stream_exited: dict,
    log_body: dict | None = None,
):
    """流式：逐帧转发，累加 usage/文本；结束或中断（客户端断连/上游断流）都落账结算。

    try/finally 保证：无论正常收尾、客户端断连（GeneratorExit）还是上游异常，
    结算与计量行都执行——中断时 usage 只含已收到部分，结算按已产出退差价，
    计量行记 interrupted 状态。生成器被丢弃未消费时 try/finally 不执行，
    资金由 guard.close() 的兜底解冻兜底（见 _release_if_unsettled）。

    端点健康与亲和的记账也在此收口：流走完才算成功（report_success + 亲和改绑，
    与非流式「forward 返回即成功」不同，forward 在这里只证明响应头 + 首事件）；
    上游断流在 except 分支即按失败计（分类口径同 failover 循环）——半死端点
    （吐完首帧即死）若被记成功，失败计数会反复清零、永不熔断，亲和还把它固定给会话。
    ``log_body`` 落账体（客户端原值；None 回落 ``body``），见 _forward_with_failover。
    """
    if log_body is None:
        log_body = body
    usage: dict | None = None
    parts: list[str] = []
    reasoning_parts: list[str] = []
    billable_parts: list[str] = []
    status = "success"
    error_message: str | None = None
    ttft: int | None = None
    finish_reason: str | None = None
    pending = bytearray()
    sent_content = False
    try:
        async for ev in result.stream:
            if pending and len(pending) + len(ev.wire) > _SSE_WRITE_LIMIT:
                # 超过合并上限时先交付之前的帧，当前帧尚未进入用量统计。
                yield bytes(pending)
                pending.clear()
            if ttft is None:
                # 首帧即上游首帧（eager_stream 已在 forward 内拉出第一事件）→ TTFT
                ttft = _elapsed_ms(start)
                proxy_metrics.record_ttft(
                    proxy_metrics.outcome_labels(ctx, entry, target, operation),
                    ttft,
                )
            finish_reason = ev.finish_reason or finish_reason  # 收尾帧才带值，取最后一个
            if ev.usage:
                usage = {**(usage or {}), **ev.usage}
            if ev.text:
                parts.append(ev.text)
                billable_parts.append(ev.text)
            if ev.reasoning:
                reasoning_parts.append(ev.reasoning)
            if ev.billable_text:
                billable_parts.append(ev.billable_text)
            # 先记错误，避免客户端读到错误帧立即断连时被当作普通中断结算。
            if ev.upstream_error:
                status = "error"
                error_message = ev.upstream_error
                if attempt is not None:
                    _note_failure(runtime, attempt, UpstreamResponseError(error_message, ev.upstream_status))
            if ev.wire:
                # 首段文本（含思考内容）立即发出；后续只合并同一上游读内的
                # 完整帧，避免突发积压时为每个 token 发起一次 socket 写入。
                if sent_content and ev.more_buffered and not ev.upstream_error and len(ev.wire) <= _SSE_WRITE_LIMIT:
                    pending.extend(ev.wire)
                    continue
                if pending:
                    pending.extend(ev.wire)
                    yield bytes(pending)
                    pending.clear()
                else:
                    yield ev.wire
                if not sent_content and (ev.text or ev.billable_text):
                    sent_content = True
                    if ev.more_buffered:
                        # 先让其他请求发出首段，再处理这一路已经到达的后续帧。
                        await asyncio.sleep(0)
            if ev.upstream_error:
                break
        # 正常收尾的必要条件按协议分两类（适配器 requires_terminal_event 声明，
        # 管道不枚举操作）：无 [DONE] 尾哨兵的协议（anthropic / responses /
        # speech）须见过终态事件（finish_reason 帧）才算正常——干净 EOF 可能只是
        # 上游提前断流，未见终态事件判 interrupted。Anthropic 的 message_start 已带
        # 占位 output_tokens=1，提前 EOF 时仍须按已收到内容估算 usage。
        if status == "success" and adapter.requires_terminal_event and finish_reason is None:
            status = "interrupted"
            error_message = "missing terminal event"
            if attempt is not None:
                _note_failure(runtime, attempt, UpstreamResponseError("missing terminal event"))
    except (GeneratorExit, asyncio.CancelledError):
        if status != "error":
            status = "interrupted"
        raise
    except Exception as e:
        status = "error"
        error_message = f"stream failed: {type(e).__name__}"
        if attempt is not None:
            _note_failure(runtime, attempt, e)
        if pending:
            # 后一帧解析失败时仍交付已经成功解析的前缀。
            yield bytes(pending)
        raise
    finally:
        if attempt is not None:
            if status == "success":
                _note_endpoint_success(runtime, attempt, hashes, scope)
            attempt.release()

        # ASGI 任务可能被直接取消。关闭上游、结算与落账必须一起完成，
        # 否则外层 guard 会把已交付的流当成未消费的响应解冻。
        async def finalize(usage: dict | None) -> None:
            # async for 不会自动关闭嵌套生成器；断连时必须一路关闭到 httpx.stream。
            close = getattr(result.stream, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    log.exception("upstream stream close failed (request_id=%s)", request_id)
            # 流式在途计数在此释放（而非 handle_inference_request 外层 finally——那在
            # StreamingResponse 对象返回时就跑，长流全程不算在途，gauge 失真）。
            # 置标记告知 guard 已释放过（guard 的 finally 见标记则不再 dec）。
            stream_exited["exited"] = True
            proxy_metrics.exit_request()
            # usage 缺失（客户端读完即断 / 上游收尾 chunk 丢失）时按已交付内容估算：
            # 否则 compute_cost 按 None→0 结算，白嫖整段输出。计量行的 interrupted
            # 状态即「token 为估算值」的标记，可事后对账。已有部分上报（如 anthropic
            # message_start 只带 input）则只补缺的半边。上游在产出前报错（error 且无
            # 任何已交付内容）时保持 usage=None——没有可归属的生成用量。
            usage_estimated = False
            # 空流没有产生可计费用量。断流之前已交付的内容仍按原规则结算。
            if status == "success" or usage or billable_parts or (status == "interrupted" and not error_message):
                usage, usage_estimated = _complete_stream_usage(usage, billable_parts, body, operation, status, target)
            await asyncio.gather(
                settle_usage(redis, ctx, entry.name, usage, reserved),
                _settle_billing(held, entry, target, adapter, usage, operation, request_id),
            )
            labels = proxy_metrics.outcome_labels(ctx, entry, target, operation)
            if adapter.records_logs:
                response_payload = {"model": entry.name, "role": "assistant", "content": "".join(parts)}
                if reasoning_parts:
                    response_payload["reasoning"] = "".join(reasoning_parts)
                spawn_log(
                    runtime,
                    build_record(
                        ctx,
                        entry,
                        target,
                        operation,
                        adapter.protocol,
                        status=status,
                        http_status=200 if status == "success" else None,
                        usage=usage,
                        usage_estimated=usage_estimated,
                        request_payload=log_body,
                        response_payload=response_payload,
                        error_message=error_message,
                        latency_ms=_elapsed_ms(start),
                        ttft_ms=ttft,
                        finish_reason=finish_reason,
                        request_id=request_id,
                        retry_count=retry_count,
                        route_reason=route_reason,
                    ),
                )
            proxy_metrics.record_outcome(
                labels,
                status=status,
                usage=usage,
                latency_ms=_elapsed_ms(start),
                retry_count=retry_count,
                stream=True,
            )

        await finish_cleanup(finalize(usage))
