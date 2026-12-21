"""/v1/* 推理路由（API 网关对外契约）。

路由层只声明路径与 operation/客户端工厂；runtime 经 ``request.app.state.proxy``
取（app.py 装配时挂载），请求生命周期统一在 inference_handler 编排。

入站形态两类：JSON（chat / messages / embeddings / rerank / responses /
audio/speech / images/generations）与 multipart（audio/transcriptions /
translations / images/edits）——后者经 ``handle_multipart_inference_request``
先做表单解析（字段集 + 文件件），其余管道与 JSON 路径完全一致。
"""

from __future__ import annotations

import uuid
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.proxyserver.inference_handler import (
    HandledError,
    _stamp_request_id,
    authenticate_http,
    handle_inference_request,
    handle_images_edits_request,
    handle_multipart_inference_request,
    maintenance_reject,
    reject_response,
)
from llmpod.apps.proxyserver.protocol import (
    get_anthropic_client,
    get_images_client,
    get_openai_client,
    get_rerank_http_client,
    get_responses_client,
    get_speech_client,
    get_transcriptions_client,
)
from llmpod.config.operations import (
    ANTHROPIC_COUNT_TOKENS,
    ANTHROPIC_MESSAGES,
    OPENAI_AUDIO_SPEECH,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_AUDIO_TRANSLATIONS,
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_IMAGES_EDITS,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_MODELS,
    OPENAI_RESPONSES,
    OPENAI_RERANK,
)
from llmpod.apps.proxyserver.voices_api import (
    handle_voice_create,
    handle_voice_delete,
    handle_voice_list,
)
from llmpod.db import get_db, get_redis
from llmpod.services.model_block_service import active_blocked_route_ids

router = APIRouter()


class _InferenceDB:
    """推理准入只读查询。快照和缓存命中时，连空的 AsyncSession 也不用建。"""

    def __init__(self, stack: AsyncExitStack):
        self._stack = stack
        self._session: AsyncSession | None = None

    async def _open(self) -> AsyncSession:
        if self._session is None:
            self._session = await self._stack.enter_async_context(asynccontextmanager(get_db)())
        return self._session

    async def execute(self, statement):
        session = await self._open()
        return await session.execute(statement)

    async def get(self, entity, ident):
        session = await self._open()
        return await session.get(entity, ident)

    async def rollback(self) -> None:
        # 准入完成后、预扣之前就要归还查询连接，不能等到 SSE 结束。
        if self._session is not None:
            await self._session.rollback()


async def inference_db():
    """回源时按请求复用 get_db 的会话和异常清理逻辑，计费与落账另开事务。"""
    async with AsyncExitStack() as stack:
        yield _InferenceDB(stack)


async def inference_redis():
    """取进程单例无需 I/O。异步依赖避免 FastAPI 每次调用都切换到工作线程。"""
    return get_redis()


async def _voice_endpoint(handler, runtime, request: Request, db, redis, **kwargs):
    """voices 三端点共通出口：响应统一盖 ``x-request-id``（拒绝也带号）。

    与推理管道同口径（``_stamp_request_id``，盖头逻辑同一处）：终端用户报障
    贴号即可反查访问日志/审计行。错误出口（鉴权/维护/路由解析拒绝）在
    handlers 内部经 ``_voice_reject`` 收敛，这里不再捕获。
    """
    request_id = uuid.uuid4().hex
    response = await handler(runtime, request, db, redis, **kwargs)
    return _stamp_request_id(response, OPENAI_AUDIO_SPEECH, request_id)


async def chat_completions(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_CHAT,
        get_client=get_openai_client,
    )


@router.post("/v1/messages")
async def messages(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=ANTHROPIC_MESSAGES,
        get_client=get_anthropic_client,
    )


@router.post("/v1/messages/count_tokens")
async def messages_count_tokens(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """Anthropic SDK 一等公民方法（Claude Code 用它做上下文 / 自动压缩判断）。

    走完整准入（鉴权 / 授权 / 限流）但不计费不落账（adapter.records_logs=False，
    且不产生 usage）；直接透传上游计数结果。
    """
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=ANTHROPIC_COUNT_TOKENS,
        get_client=get_anthropic_client,
    )


@router.post("/v1/embeddings")
async def embeddings(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_EMBEDDINGS,
        get_client=get_openai_client,
    )


@router.post("/v1/rerank")
async def rerank(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_RERANK,
        get_client=get_rerank_http_client,
    )


@router.post("/v1/responses")
async def responses(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """OpenAI Responses API（Codex 等编码代理的原生协议）。

    纯透传：仅回写 model 别名；usage/终态事件由适配器逐帧抽出（计费/落账用），
    客户端收到的事件流与直连引擎一致（无 [DONE] 尾哨兵）。
    """
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_RESPONSES,
        get_client=get_responses_client,
    )


@router.post("/v1/audio/speech")
async def audio_speech(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """OpenAI TTS（JSON 入站；二进制 / SSE / 裸音频流三种出站形态）。"""
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_AUDIO_SPEECH,
        get_client=get_speech_client,
    )


@router.post("/v1/audio/transcriptions")
async def audio_transcriptions(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """OpenAI STT 转写（multipart 入站：file + model 必填）。"""
    return await handle_multipart_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_AUDIO_TRANSCRIPTIONS,
        get_client=get_transcriptions_client,
    )


@router.post("/v1/audio/translations")
async def audio_translations(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """OpenAI STT 翻译（multipart 入站；输出恒英语，无 language 字段）。"""
    return await handle_multipart_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_AUDIO_TRANSLATIONS,
        get_client=get_transcriptions_client,
    )


@router.post("/v1/images/generations")
async def images_generations(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """OpenAI 文生图（JSON 入站；b64_json / file 两种响应形态，按张×尺寸计费）。"""
    return await handle_inference_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_IMAGES_GENERATIONS,
        get_client=get_images_client,
    )


@router.post("/v1/images/edits")
async def images_edits(
    request: Request,
    db: _InferenceDB = Depends(inference_db),
    redis=Depends(inference_redis),
):
    """OpenAI 图片编辑（multipart 入站：image / image[] + prompt + mask；JSON
    入站：官方形态 ``images`` 数组，data URL 内嵌图物化成文件件走同一条
    multipart 转发路，远程 http(s) URL 引用在部署开关
    ``images_url_reference_enabled`` 打开时转成引擎表单 url/url[] 字段、由
    引擎侧取图；file_id 恒不支持——依赖 Files API，拍板不建）。
    """
    return await handle_images_edits_request(
        request.app.state.proxy,
        request,
        db,
        redis,
        operation=OPENAI_IMAGES_EDITS,
        get_client=get_images_client,
    )


@router.get("/v1/audio/voices")
async def voices_list(
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis=Depends(inference_redis),
):
    """音色列举：本 Key 的音色（映射表）；带 ``model`` 时附引擎预置音色。"""
    return await _voice_endpoint(handle_voice_list, request.app.state.proxy, request, db, redis)


@router.post("/v1/audio/voices")
async def voices_create(
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis=Depends(inference_redis),
):
    """音色注册（multipart：model + name + audio_sample | speaker_embedding）。

    ``name`` 换成网关生成的引擎唯一名（永不示出），``consent`` 代填平台合成值；
    成功回 ``{"id": 平台id, "name": 展示名}``。
    """
    return await _voice_endpoint(handle_voice_create, request.app.state.proxy, request, db, redis)


@router.delete("/v1/audio/voices/{platform_id}")
async def voices_delete(
    platform_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis=Depends(inference_redis),
):
    """校验音色归属并从原端点删除音色。外部端点的普通 404 不会清除映射。"""
    return await _voice_endpoint(
        handle_voice_delete, request.app.state.proxy, request, db, redis, platform_id=platform_id
    )


@router.get("/v1/models")
async def list_models(
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis=Depends(inference_redis),
):
    # 请求号盖章与推理管道同口径（_stamp_request_id，OpenAI 惯例头）：鉴权/
    # 维护拒绝也要带号，客户端 SDK 启动轮询被拒时贴号可反查访问日志
    request_id = uuid.uuid4().hex
    try:
        ctx = await authenticate_http(request, db, redis)
    except HandledError as e:
        if e.reject_reason is not None:
            response = reject_response(e.meta, OPENAI_MODELS, e.response, e.reject_reason)
        else:
            response = e.response
        return _stamp_request_id(response, OPENAI_MODELS, request_id)

    # 维护模式与推理管道共用 maintenance_reject 判定口径：租户 Key 拒
    # （平台直发 Key 放行），拒绝走 reject 计数、不落 request_log。
    snap = await request.app.state.proxy.get_or_build(db)
    rejected = maintenance_reject(snap.maintenance, ctx)
    if rejected is not None:
        response = reject_response(
            {"key_id": ctx.key_id, "tenant_id": ctx.tenant_id}, OPENAI_MODELS, rejected, "maintenance"
        )
        return _stamp_request_id(response, OPENAI_MODELS, request_id)

    # 可见口径与 authz 一致：published 且不被本租户封禁且命中 key 的 allowed_models。
    # 列表读快照（内存，零 PG 查询）：本端点被客户端 SDK 启动时轮询，扛得住才要紧；
    # 新发布的名字最长 3s 后出现，与调用路径的回源旁路（即时）不冲突——SDK 列表
    # 刷新容忍秒级滞后，等不到下一轮的客户端可直接发起调用。封禁集保持点查：
    # 它不在快照里，且管理端封禁要求下一个请求立即生效（与 authz 同源同口径）。
    blocked_ids: set[int] = set()
    if ctx.tenant_id is not None:
        blocked_ids = await active_blocked_route_ids(db, ctx.tenant_id)

    data = [
        {"id": entry.name, "object": "model", "created": 0, "owned_by": "llmpod"}
        for entry in snap.routes.values()
        if entry.status == "published"
        and entry.route_id not in blocked_ids
        and (not ctx.allowed_models or entry.name in ctx.allowed_models)
    ]
    return {"object": "list", "data": data}


@router.get("/health")
async def health():
    return {"status": "ok", "service": "llmpod-proxyserver"}


@router.get("/metrics")
async def metrics(request: Request):
    """默认输出低基数 Prometheus 指标。管理端凭专用 Accept 拉取业务增量。"""
    from prometheus_client import generate_latest

    from llmpod.apps.proxyserver import metrics as proxy_metrics
    from llmpod.config.settings import settings
    from llmpod.core.metrics_auth import verify_metrics_token
    from llmpod.core.proxy_stats import STATS_ACK_HEADER, STATS_MEDIA_TYPE

    denied = verify_metrics_token(request, settings.metrics_token)
    if denied is not None:
        return denied
    headers = {"Cache-Control": "no-store", "Vary": "Accept"}
    if request.headers.get("accept") == STATS_MEDIA_TYPE:
        return Response(
            content=proxy_metrics.stats.export(request.headers.get(STATS_ACK_HEADER)),
            media_type=STATS_MEDIA_TYPE,
            headers=headers,
        )
    return Response(
        content=generate_latest(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
        headers=headers,
    )
