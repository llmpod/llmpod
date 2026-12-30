"""音色管理面（/v1/audio/voices 三端点）：轻量代理 + 归属校验。

不接推理计费管道（无 usage/预扣/结算）：鉴权 → 归属过滤/校验 → 定向转发 →
映射表读写。与推理管道共用的只有鉴权（authenticate_http）、维护态判定与
授权（authorize——注册/列举带 model 时按路由授权）。审计走 AuditLog（数据面
首个写审计的面：管理动作无 request_log 计量行可落，归属变更必须留痕，见
``_audit_voice``）。

注册和预置音色查询复用语音合成候选池。注册不做失败切换，映射记录实际注册端点。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from llmpod.apps.proxyserver.authz import AuthorizationError, authorize
from llmpod.apps.proxyserver.inference_handler import (
    HandledError,
    _face_candidates,
    authenticate_http,
    error_response,
    maintenance_reject,
    reject_response,
    upstream_error_response,
)
from llmpod.apps.proxyserver.multipart_in import FormReadError, form_reject_parts, read_multipart
from llmpod.apps.proxyserver.protocol.audio import is_audio_error
from llmpod.apps.proxyserver.protocol.base import (
    bearer_auth_headers,
    get_shared_client,
    multipart_args,
    normalize_api_base,
)
from llmpod.apps.proxyserver.request_body import BodyTooLargeError, read_json_bounded
from llmpod.apps.proxyserver.snapshot import RouteTarget, engine_targets
from llmpod.apps.proxyserver.voice import (
    RegisteredVoice,
    VOICE_NOT_FOUND_MESSAGE,
    consent_placeholder,
    generate_engine_name,
    generate_platform_id,
    invalidate_voice_cache,
    looks_like_engine_name,
)
from llmpod.config.operations import OPENAI_AUDIO_SPEECH
from llmpod.config.settings import settings
from llmpod.models import ModelEndpoint
from llmpod.apps.proxyserver.models.voice_mapping import VOICE_NAME_MAX_CHARS, VoiceMapping
from llmpod.services.audit_service import build_audit_row

log = logging.getLogger("llmpod.proxyserver.voices")

# 音色面上游路径：不带版本根（拼接前先 normalize_api_base，裸 host:port 会补
# /v1，这里再带会双拼成 /v1/v1/audio/voices）
_VOICES_FACE_PATH = "/audio/voices"


def _voice_error(status: int, message: str, code: str = "voice_error") -> JSONResponse:
    """音色面错误体（OpenAI 信封，英文——数据面协议错误惯例）。"""
    return error_response("openai", status, message, "invalid_request_error", code)


def _check_voice_result(resp: httpx.Response, *, deleting: bool = False, local: bool = False) -> None:
    """本地引擎按约定用 404 表示已删除。外部服务的路径 404 不能证明音色不存在。"""
    if deleting and resp.status_code == 404 and local:
        return
    if deleting and resp.status_code == 404:
        try:
            payload = resp.json()
        except (ValueError, RecursionError):
            payload = None
        if isinstance(payload, dict):
            error = payload.get("error", payload)
            if isinstance(error, dict) and error.get("code") == "voice_not_found":
                return
    resp.raise_for_status()
    if resp.status_code == 202:
        raise httpx.HTTPError("upstream voice operation still pending")
    if not resp.content:
        return
    try:
        payload = resp.json()
    except (ValueError, RecursionError) as exc:
        raise httpx.HTTPError("invalid upstream voice response") from exc
    if not isinstance(payload, dict) or is_audio_error(payload) or (deleting and payload.get("deleted") is False):
        raise httpx.HTTPError("upstream voice operation failed")


def _voice_reject(e: HandledError) -> JSONResponse:
    """voices 的 HandledError 出口：打拒绝指标（无 reason 的直出响应原样返回）。

    voices 不接推理管道的统一 try/except，这里就是本面唯一的捕获点——漏了
    会让鉴权失败/维护拒绝以未捕获异常回 500。指标记到 speech 面（音色是
    speech 面的附属资源；voices 自身不设操作常量）。
    """
    if e.reject_reason is None:
        return e.response
    return reject_response(e.meta, OPENAI_AUDIO_SPEECH, e.response, e.reject_reason)


def _audit_voice(db, *, action: str, ctx, platform_id: str, result: str, detail: dict) -> None:
    """音色注册/删除落审计行（归属变更留痕；失败只打日志不阻断主流程）。

    actor 记 system（数据面请求方是 API Key 不是用户，Key 与租户归在
    detail；管理端用户主体将来若直管音色可另记 user 行）；tenant_id 按 Key
    归属落（NULL=平台直发 Key，与 audit_log 列口径一致）。行构造走
    ``build_audit_row``（字段归一化的唯一定义处；本路径要在请求事务内
    落行，故只借构造器，不走 ``write_audit`` 的独立 session）。
    """
    row = build_audit_row(
        actor_type="system",
        actor_id=0,
        action=action,
        tenant_id=ctx.tenant_id,
        resource_type="voice",
        resource_id=platform_id,
        result=result,
        detail={"api_key_id": ctx.key_id, "tenant_id": ctx.tenant_id, **detail},
    )
    db.add(row)
    log.info("voice audit (action=%s key=%s voice=%s result=%s)", action, ctx.key_id, platform_id, result)


async def _admit(runtime, request, db, redis, *, model: str | None):
    """音色面共通准入：鉴权 → 维护态 →（带 model 时）路由解析 + 授权。

    返回 (ctx, entry|None)；失败抛 :class:`HandledError`（由 ``_voice_reject``
    在各 handler 的捕获点转出口）。model 为 None（无路由语义的调用）时
    entry 也为 None。
    """
    ctx = await authenticate_http(request, db, redis)
    rejected = maintenance_reject((await runtime.get_or_build(db)).maintenance, ctx)
    if rejected is not None:
        raise HandledError(
            rejected, reject_reason="maintenance", meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id}
        )
    if model is None:
        return ctx, None
    entry = await runtime.resolve(db, model)
    if entry is None:
        raise HandledError(
            error_response("openai", 404, f"model {model!r} not found", "invalid_request_error", "model_not_found"),
            reject_reason="model_not_found",
            meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": model},
        )
    try:
        await authorize(runtime, db, ctx, entry)
    except AuthorizationError as e:
        code = "model_not_allowed" if "not allowed" in e.reason else "permission_denied"
        raise HandledError(
            error_response("openai", 403, e.reason, "permission_error", code),
            reject_reason=code,
            meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id, "model_alias": model},
        )
    return ctx, entry


def _speech_targets(entry, runtime):
    candidates = _face_candidates(entry, OPENAI_AUDIO_SPEECH)
    if runtime is None:
        return candidates
    return tuple(t for t in candidates if runtime.tunnels.available(t.engine))


def _speech_capable_target(entry, runtime=None):
    """按合成请求的候选规则，取最高优先级组的第一个端点。"""
    return max(_speech_targets(entry, runtime), key=lambda t: t.priority, default=None)


async def _voice_create_fields(request: Request) -> tuple[dict, list]:
    """注册入站双形态：multipart 表单（SDK 上传样本路径）或 JSON（官方
    ``CreateVoicePromptRequest``——``type=prompt`` 文字建声：name / prompt /
    script_hint 等都是标量字段，无文件件）。

    JSON 的标量字段直接降级为表单字段走同一条上游转发（上游只收表单）；引擎
    是否支持 prompt 建声由上游裁决，网关不替引擎判断能力（透传原则）。两种
    形态失败都抛 FormReadError（JSON 解析失败归入同一错误出口）。
    """
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return await read_multipart(request, settings.proxy_max_audio_body_bytes)
    try:
        body = await read_json_bounded(request, settings.proxy_max_audio_body_bytes)
    except BodyTooLargeError as e:
        raise FormReadError(str(e), too_large=True) from e
    except ValueError as e:
        raise FormReadError("invalid json body") from e
    if not isinstance(body, dict):
        raise FormReadError("request body must be a json object")
    fields: dict[str, object] = {}
    for key, value in body.items():
        if value is None:
            continue
        if not isinstance(value, (str, int, float, bool)):
            raise FormReadError(f"unsupported json field type for {key!r}")
        fields[key] = value
    return fields, []


async def handle_voice_list(runtime, request: Request, db, redis):
    """无 model 时管理本 Key 全部音色；指定 model 时仅提供该路由可用的合成选项。"""
    model = request.query_params.get("model")
    try:
        ctx, entry = await _admit(runtime, request, db, redis, model=model)
    except HandledError as e:
        return _voice_reject(e)

    targets = _speech_targets(entry, runtime) if entry is not None else ()
    if targets:
        # 等待各副本响应期间不占用数据库连接。
        await db.rollback()
    catalogs = await asyncio.gather(*(_fetch_voices(target, runtime) for target in targets))
    if targets and all(catalog is None for catalog in catalogs):
        return error_response("openai", 502, "voice list unavailable", "api_error", "voice_list_unavailable")

    rows = list((await db.execute(select(VoiceMapping).where(VoiceMapping.api_key_id == ctx.key_id))).scalars())
    presets: list[str] = []
    if entry is not None:
        # 预置名不绑定端点，合成时可能分流至任一候选；无法确认的预置名不展示。
        # 本 Key 下同名的自定义音色在 resolve_voice 中优先于预置名。
        shadowed = {row.display_name for row in rows}
        if catalogs and all(catalog is not None for catalog in catalogs):
            names = [catalog[0] for catalog in catalogs if catalog is not None]
            common = set.intersection(*map(set, names))
            presets = [name for name in dict.fromkeys(names[0]) if name in common and name.lower() not in shadowed]

        # 每个注册音色只在自己的端点上合成，其他副本缺少该样本不影响可用性。
        by_endpoint = {
            target.endpoint_id: (target, catalog[1])
            for target, catalog in zip(targets, catalogs, strict=True)
            if catalog is not None
        }
        available = []
        for row in rows:
            if row.endpoint_id not in by_endpoint:
                continue
            target, uploaded_names = by_endpoint[row.endpoint_id]
            if RegisteredVoice.from_row(row).available_on(target) and (
                uploaded_names is None or row.engine_name in uploaded_names
            ):
                available.append(row)
        rows = available

    uploaded = [
        {
            "id": row.platform_id,
            "name": row.display_name,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]
    return JSONResponse({"voices": presets, "uploaded_voices": uploaded})


@asynccontextmanager
async def _voice_client(runtime, engine):
    client = get_shared_client()
    if engine and engine.mode == "tunnel":
        async with runtime.tunnels.client(engine, client.timeout) as tunnel:
            yield tunnel
    else:
        yield client


async def _fetch_voices(target: RouteTarget, runtime=None) -> tuple[list[str], set[str] | None] | None:
    """区分上游未提供上传清单与明确返回空清单，永不直接公开上游上传记录。"""
    url = normalize_api_base(target.api_base).rstrip("/") + _VOICES_FACE_PATH
    try:
        async with _voice_client(runtime, target.engine) as client:
            resp = await client.get(url, headers=bearer_auth_headers(target.api_key), timeout=5.0)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("voices"), list):
            raise ValueError("invalid voice list")
        uploaded = data.get("uploaded_voices")
        uploaded_names = None
        if uploaded is not None:
            if not isinstance(uploaded, list):
                raise ValueError("invalid uploaded voice list")
            uploaded_names = {
                value.strip().lower()
                for item in uploaded
                for value in ((item.get("id"), item.get("name")) if isinstance(item, dict) else (item,))
                if isinstance(value, str)
            }
        # Omni 将上传音色和占位符 default 也放入 voices，二者都不代表可选的预置音色。
        presets = []
        for value in data["voices"]:
            if not isinstance(value, str) or not (name := value.strip()):
                continue
            key = name.lower()
            if looks_like_engine_name(key) or key.startswith("voice_") or (uploaded_names and key in uploaded_names):
                continue
            if target.engine_type == "vllm-omni" and key == "default":
                continue
            presets.append(name)
        return presets, uploaded_names
    except (httpx.HTTPError, ValueError, RecursionError):
        log.warning("音色列表查询失败 (endpoint=%s)", target.endpoint_id, exc_info=True)
        return None


async def handle_voice_create(runtime, request: Request, db, redis):
    """POST /v1/audio/voices：注册音色（multipart：model + name + audio_sample
    |speaker_embedding；JSON：官方 ``type=prompt`` 文字建声形态，见
    ``_voice_create_fields``）。

    ``model`` 是网关侧扩展字段（omni 原表单没有——引擎层无路由概念，注册到
    哪个引擎由网关决定）：按它解析路由并选端点。``name`` / ``consent`` 由网关
    接管：name 换成生成的引擎唯一名（永不示出），consent 代填平台合成值。
    成功落映射行并回 ``{"id": 平台id, "name": 展示名}``（id 给程序、name 给人看）。
    """
    try:
        fields, files = await _voice_create_fields(request)
    except FormReadError as e:
        status, code = form_reject_parts(e)
        return error_response("openai", status, str(e), "invalid_request_error", code)
    model = fields.get("model")
    raw_name = fields.get("name")
    display_name = raw_name.strip().lower() if isinstance(raw_name, str) else ""
    if not isinstance(model, str) or not model:
        return error_response("openai", 400, "missing model", "invalid_request_error", "missing_model")
    if not display_name:
        return error_response("openai", 400, "missing voice name", "invalid_request_error", "missing_voice_name")
    if len(display_name) > VOICE_NAME_MAX_CHARS:
        # 超列宽（String(255)）的 flush 会 DataError 500，且引擎侧已注册成功、
        # 音色成孤儿——长度前置拦截
        return error_response("openai", 400, "voice name too long", "invalid_request_error", "invalid_voice_name")
    if looks_like_engine_name(display_name):
        return _voice_error(400, "invalid voice name", "invalid_voice_name")

    try:
        ctx, entry = await _admit(runtime, request, db, redis, model=model)
    except HandledError as e:
        return _voice_reject(e)
    target = _speech_capable_target(entry, runtime) if entry is not None else None
    if target is None:
        return error_response(
            "openai",
            503,
            f"no available endpoint for {model!r} ({OPENAI_AUDIO_SPEECH})",
            "service_unavailable",
            "no_available_endpoint",
        )

    # 同 Key 展示名唯一：预检挡常规重复（唯一索引兜并发窗口，撞索引回同款 409，
    # 见下方 flush 的 IntegrityError 捕获——引擎侧可能已注册出孤儿音色，只能
    # 留给引擎自然淘汰/人工清理，网关侧不自动补偿删除）
    existed = list((await db.execute(select(VoiceMapping).where(VoiceMapping.api_key_id == ctx.key_id))).scalars())
    if any(r.display_name == display_name for r in existed):
        return _voice_error(409, "voice name already exists for this api key")

    if target.deployment_id is None:
        # 选路快照可能滞后。锁定外部端点至映射提交，避免登记期间被改址或删除。
        stmt = (
            select(ModelEndpoint)
            .where(ModelEndpoint.id == target.endpoint_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        current = (await db.execute(stmt)).scalar_one_or_none()
        if current is None or current.deployment_id is not None or current.api_base != target.api_base:
            return _voice_error(503, "voice endpoint changed, please retry")

    platform_id = generate_platform_id()
    engine_name = generate_engine_name(ctx.tenant_id, ctx.key_id)

    # 上游表单：客户端字段透传，name/consent 换网关侧值（omni 只登记不校验
    # consent——代填值留平台溯源前缀）
    upstream_fields = {k: v for k, v in fields.items() if k not in ("name", "consent", "model")}
    upstream_fields["name"] = engine_name
    upstream_fields["consent"] = consent_placeholder(ctx.tenant_id, ctx.key_id)

    url = normalize_api_base(target.api_base).rstrip("/") + _VOICES_FACE_PATH
    # 文件件重建与字段过滤走 multipart_args（与推理面同一条构造路径：
    # dict 形态供 AsyncClient、``__`` 前缀键跳过——upstream_fields 已无
    # name/consent/model，全部进上游表单）
    try:
        async with _voice_client(runtime, target.engine) as client:
            resp = await client.post(
                url, **multipart_args(upstream_fields, files), headers=bearer_auth_headers(target.api_key)
            )
        _check_voice_result(resp)
    except httpx.HTTPError as e:
        log.warning("voice register upstream error (endpoint=%s): %r", target.endpoint_id, e)
        return upstream_error_response(e)

    db.add(
        VoiceMapping(
            platform_id=platform_id,
            display_name=display_name,
            api_key_id=ctx.key_id,
            engine_name=engine_name,
            deployment_id=target.deployment_id,
            endpoint_id=target.endpoint_id,
        )
    )
    _audit_voice(
        db,
        action="create",
        ctx=ctx,
        platform_id=platform_id,
        result="success",
        detail={"display_name": display_name, "endpoint_id": target.endpoint_id, "deployment_id": target.deployment_id},
    )
    # flush 先落 identity（FakeSession 桩靠 flush 入 store；真实 session 由
    # commit 隐式 flush，显式 flush 无害且让测试桩同口径）。撞唯一索引
    # （uq_voice_mapping_key_name，并发同名注册的窗口）：回与预检同款 409，
    # 不让 IntegrityError 打穿成 500
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        return _voice_error(409, "voice name already exists for this api key")
    await db.commit()
    # 解析读侧的进程缓存失效（同进程写读：注册后下一请求即可用，不等 TTL）
    invalidate_voice_cache(ctx.key_id)
    log.info(
        "voice registered (key=%s tenant=%s name=%r endpoint=%s)",
        ctx.key_id,
        ctx.tenant_id,
        display_name,
        target.endpoint_id,
    )
    return JSONResponse({"id": platform_id, "name": display_name})


async def handle_voice_delete(runtime, request: Request, db, redis, platform_id: str):
    """DELETE /v1/audio/voices/{平台id}：校验归属 → 换引擎名删上游 → 删映射行。

    归属不符与查无此名同一文案。无法定位原服务或上游未确认删除时保留映射。
    """
    try:
        ctx = await authenticate_http(request, db, redis)
    except HandledError as e:
        return _voice_reject(e)
    rejected = maintenance_reject((await runtime.get_or_build(db)).maintenance, ctx)
    if rejected is not None:
        return _voice_reject(
            HandledError(
                rejected,
                reject_reason="maintenance",
                meta={"key_id": ctx.key_id, "tenant_id": ctx.tenant_id},
            )
        )
    found = list((await db.execute(select(VoiceMapping).where(VoiceMapping.platform_id == platform_id))).scalars())
    row = found[0] if found else None
    if row is None or row.api_key_id != ctx.key_id:
        # 删除被归属拒绝也留审计行（result=failed：尝试性操作的审计线索，
        # 与管理端失败审计同口径）；行不存在属正常终态不留痕
        if row is not None:
            _audit_voice(
                db,
                action="delete",
                ctx=ctx,
                platform_id=platform_id,
                result="failed",
                detail={"reason": "not_permitted"},
            )
            await db.flush()
            await db.commit()
        return _voice_error(404, VOICE_NOT_FOUND_MESSAGE, "voice_not_found")

    endpoint = None
    if row.endpoint_id is not None:
        endpoint = await db.get(ModelEndpoint, row.endpoint_id)
        if endpoint is not None and endpoint.deployment_id != row.deployment_id:
            endpoint = None
    # 同部署的其他副本没有原音色，不能用它的 404 确认删除。
    if endpoint is None:
        return _voice_error(503, "original voice endpoint unavailable")
    url = normalize_api_base(endpoint.api_base).rstrip("/") + _VOICES_FACE_PATH + "/" + row.engine_name
    engine = (await engine_targets(db, [endpoint])).get(endpoint.id)
    if endpoint.deployment_id is not None and engine is None:
        return _voice_error(503, "original voice endpoint unavailable")
    client = get_shared_client()
    headers = bearer_auth_headers(endpoint.api_key)
    try:
        if engine and engine.mode == "tunnel":
            async with runtime.tunnels.voice_delete_client(engine, client.timeout) as tunnel:
                resp = await tunnel.delete(url, headers=headers)
        else:
            resp = await client.delete(url, headers=headers)
        _check_voice_result(resp, deleting=True, local=row.deployment_id is not None)
    except httpx.HTTPError as e:
        log.warning("voice delete upstream error (endpoint=%s): %r", endpoint.id, e)
        return upstream_error_response(e)
    await db.delete(row)
    _audit_voice(db, action="delete", ctx=ctx, platform_id=platform_id, result="success", detail={})
    await db.flush()
    await db.commit()
    # 解析读侧的进程缓存失效：名表少一行 + 平台 id 行整个消失，两表都清
    invalidate_voice_cache(ctx.key_id, platform_id=platform_id)
    log.info("voice deleted (key=%s platform_id=%s)", ctx.key_id, platform_id)
    return JSONResponse({"success": True})
