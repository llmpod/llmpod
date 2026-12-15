"""来源端点连通性探测与上游模型清单拉取（管理端专用）。

探测：接入/编辑前置闸门 + ``/admin/endpoints/test`` 诊断。
模型清单拉取：``/admin/endpoints/models`` 的发现出口 + 登记时其余模型的成员资格
校验（共用 :func:`fetch_upstream_models`）。

管理端此前从不验证来源端点：登记外部端点时 ``health_status`` 无条件写死 healthy
（``services/endpoint_service.py``），全仓没有一处连过上游；而网关拿
``health_status != "healthy"`` 当候选闸门（``apps/proxyserver/snapshot.py:101``）。
状态不可信，这道准入闸门即形同虚设——Key 填错、地址写错的端点照样进池，直到真跑业务
流量才炸。本模块把「真的连一次」补上。

按首个声明操作发送最小真实请求。沿用网关的地址和鉴权规则，JSON、文件上传和音频
响应分别按对应协议处理。所有响应均受墙钟和字节数限制。

**探测失败只是「此刻不通」**：本模块不写任何库、不打任何标记——写回与否是路由层的决定
（见 ``routes/admin/endpoints.py`` 的 ``/test``）。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import time
import wave
from dataclasses import dataclass, field

import httpx

from llmpod.apps.proxyserver.protocol.audio import (
    InvalidSpeechResponse,
    is_transcription_result,
    validate_speech_response,
)
from llmpod.apps.proxyserver.protocol.base import (
    bearer_auth_headers,
    bearer_headers,
    face_url,
    json_payload,
    normalize_api_base,
    resolve_url,
)
from llmpod.apps.proxyserver.protocol.images import has_image
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.config.operations import (
    ANTHROPIC_COUNT_TOKENS,
    ANTHROPIC_MESSAGES,
    IMAGE_OPERATIONS,
    OPENAI_AUDIO_SPEECH,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_AUDIO_TRANSLATIONS,
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_IMAGES_EDITS,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_RERANK,
    OPENAI_RESPONSES,
    TRANSCRIPTION_OPERATIONS,
)
from llmpod.config.settings import settings
from llmpod.core.exceptions import LLMPodValidationError
from llmpod.models import ModelEndpoint

# 与网关使用同一地址策略，非主面忽略行上的自定义主路径。
_FACE_PATH = {
    OPENAI_CHAT: "/chat/completions",
    OPENAI_RESPONSES: "/responses",
    OPENAI_EMBEDDINGS: "/embeddings",
    OPENAI_RERANK: "/rerank",
    ANTHROPIC_MESSAGES: "/messages",
    ANTHROPIC_COUNT_TOKENS: "/messages",
    OPENAI_AUDIO_SPEECH: "/audio/speech",
    OPENAI_AUDIO_TRANSCRIPTIONS: "/audio/transcriptions",
    OPENAI_AUDIO_TRANSLATIONS: "/audio/translations",
    OPENAI_IMAGES_GENERATIONS: "/images/generations",
    OPENAI_IMAGES_EDITS: "/images/edits",
}
# 512×512 纯色 PNG，编辑探测不依赖外部图片或图像处理库。
_PROBE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAgAAAAIAAQAAAADcA+lXAAAANklEQVR4nO3BAQEAAACCIP+vbkhA"
    "AQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB8G4IAAAHSeInwAAAAAElFTkSuQmCC"
)
# 族缺省探测面：行未声明 operations 时按族探主面（openai→chat、anthropic→messages）
_FAMILY_FACE = {"openai": OPENAI_CHAT, "anthropic": ANTHROPIC_MESSAGES}
# anthropic 版本缺省值：适配器里那份是 ``protocol/anthropic.py`` 的模块私有常量，管理端
# 不去把它公开化（那是别人的文件），手抄一份 + 守卫测试比对适配器实际发出的请求。
_ANTHROPIC_VERSION = "2023-06-01"
# 探测提示词：只要一个 token 的回应，内容本身无意义
_PROBE_PROMPT = "ping"
# 错误原文的截断口径：先按字节粗截再解码（错误信封都很短，而填错地址可能回整页 HTML，
# 没必要为读出 500 字而把几 MB 解成 str），再按字符收口到 _DETAIL_LIMIT。
# 字节数 = 字符上限 × 4，对任何 utf-8 输入都不少于 _DETAIL_LIMIT 字符，两步不会互相截短。
_DETAIL_LIMIT = 500
_DETAIL_BYTES = _DETAIL_LIMIT * 4
# 探测响应体的字节上限：流式收体、超限即断——非流式会把整个响应物化进内存，错配地址
# （文件服务/大 blob）在墙钟内可灌满管理端内存。最小探测应答（含错误信封）远小于此。
_PROBE_BODY_BYTES = 64 * 1024
# 模型清单响应体的字节上限：清单比最小探测应答大得多（聚合网关数百模型 × 每条
# 百余字节），探测的 64KB 会误杀；1MiB 覆盖千级模型仍远离内存风险。
_MODELS_BODY_BYTES = 1024 * 1024
# anthropic /models 默认每页 20 条，不带 limit 只能看到 20 个模型；1000 是其单页
# 上限，一次拉满即够选模型（不做翻页循环）。openai 系不带参数：兼容网关对陌生
# query 参数有直接 400 的，不冒这个险。
_ANTHROPIC_MODELS_LIMIT = 1000


@dataclass(frozen=True)
class ProbeTarget:
    """一次探测的完整输入。

    值语义（``==`` 即「同一份连接配置」）是刻意的：闸门据此判定「这次编辑到底有没有动
    连接配置」，/test 据此判定「探的是不是该行存的那份配置」。字段清单只有这一份，
    「少比一个字段」在结构上不可能发生。``operation`` 刻意**不参与**等值比较——它是
    探测目标的面选择，不是连接配置；改声明不该触发「配置变了」的重新探测。
    """

    protocol: str
    api_base: str
    path: str | None
    served_model: str
    api_key: str | None
    # 探测的承接面（操作常量）：决定探测地址与请求体形状。行未声明时按族缺省主面
    operation: str = field(compare=False, default=OPENAI_CHAT)

    @classmethod
    def from_stored(cls, endpoint: ModelEndpoint) -> ProbeTarget:
        """已存行的连接配置（探测的回落来源与同一性基准）；探测面取声明的首个承接面。"""
        declared = endpoint.operations or []
        return cls(
            protocol=endpoint.protocol,
            api_base=endpoint.api_base,
            path=endpoint.path,
            served_model=endpoint.served_model,
            api_key=endpoint.api_key,
            operation=declared[0] if declared else _FAMILY_FACE.get(endpoint.protocol, OPENAI_CHAT),
        )

    def matches(self, stored: ProbeTarget | None, *, check_operation: bool = False) -> bool:
        """是否就是那份已存配置（``stored=None`` = 没有可比对的行 → False）。

        同一性判定的**唯一**定义处：闸门据它决定「要不要探」，``/test`` 据它决定「要不要
        把结论写回该行」。两处各写一遍 ``stored is not None and target == stored`` 时，
        改口径（比如将来不比 ``path``）只改一处就会静默分叉。
        """
        if stored is None or self != stored:
            return False
        # 试探其他操作不应覆盖已登记操作的健康状态。
        return not check_operation or self.operation == stored.operation


@dataclass(frozen=True)
class EndpointProbeResult:
    """一次探测的结论（原样呈现给运维：地址、状态码、上游原文、耗时）。"""

    healthy: bool
    url: str  # 实际探测地址：运维一眼看出「探的不是我以为的那个地址」
    status_code: int | None = None  # 上游 HTTP 状态；连接/超时类失败为 None
    detail: str | None = None  # 上游响应体原文或连接异常文案；健康时为 None
    elapsed_ms: int = 0


def probe_applies(endpoint: ModelEndpoint) -> bool:
    """该行是否适用探测：本地部署端点不适用。

    本地端点的健康由部署状态投影独占（``services/deployment_projection.py``），探测结论
    会被投影覆盖——故既不探（update 直接跳过），也拒答（``/test`` 422：答了是误导）。
    规则只此一处：两个入口各写一遍 ``deployment_id is None`` 时，将来放宽口径只会改到一处。
    """
    return endpoint.deployment_id is None


def merge_target(
    *,
    stored: ProbeTarget | None = None,
    protocol: str | None = None,
    api_base: str | None = None,
    path: str | None = None,
    served_model: str | None = None,
    api_key: str | None = None,
    operations: list[str] | None = None,
) -> ProbeTarget:
    """请求体字段优先、缺省回落已存配置（「不传=不改」契约，同 ``update_endpoint``）。

    回落是必需的而非便利：编辑弹窗不回传已存 API Key（``ModelEndpointOut`` 不含该字段），
    不回落的编辑会拿空 Key 去探、必然 401，把「改个名字」也拦死。

    ``path`` / ``api_key`` 把空串也当「未提供」回落：客户端把未编辑的空输入序列化成 ""
    并不罕见，而 "" 会让 bearer_headers 掉头、让同一性比较误判「配置变了」——None 与 ""
    在这两处语义本就等价（resolve_url 对 ""/None 同样处理）。

    **存储的 Key 只发往存储的地址**：本次显式换了 ``api_base`` 且未自带 Key 时，不回落
    已存 Key——否则任何持 ENDPOINT_UPDATE 的调用方都能把别人的 Key 引到自己填的地址
    （该 Key 全仓唯一读路径就是这里，``ModelEndpointOut`` 不含它）。换地址试新 Key 就
    连 Key 一起传。
    """
    base = (
        stored
        if stored is not None
        else ProbeTarget(protocol="", api_base="", path=None, served_model="", api_key=None)
    )
    if api_base is not None and api_base != base.api_base and not api_key:
        merged_api_key = None  # 换地址不带走存储 Key：宁可探出 401（结论仍真实），不外发凭据
    else:
        merged_api_key = api_key if api_key else base.api_key
    merged_protocol = protocol if protocol is not None else base.protocol
    # 显式换了族 → 探测面回落该族缺省主面（原面属于旧族，地址/请求体形状都不对）
    merged_operation = (
        _FAMILY_FACE.get(merged_protocol, OPENAI_CHAT)
        if protocol is not None and protocol != base.protocol
        else base.operation
    )
    if operations is not None:
        merged_operation = operations[0] if operations else _FAMILY_FACE.get(merged_protocol, OPENAI_CHAT)
    return ProbeTarget(
        protocol=merged_protocol,
        api_base=api_base if api_base is not None else base.api_base,
        path=path if path else base.path,
        served_model=served_model if served_model is not None else base.served_model,
        api_key=merged_api_key,
        operation=merged_operation,
    )


async def probe_endpoint(target: ProbeTarget) -> EndpointProbeResult:
    """按声明的操作向该端点发一次最小请求并回报结论。

    除入参问题（协议无法推导探测地址）外**从不抛异常**：探测失败是「此刻不通」这个业务
    结论，不是本函数的异常——调用方（闸门 / 诊断接口）各自决定怎么表达它。

    双层时限：``httpx`` 的分段超时（同一常量）管「连接不上/两次读之间卡死」的快速失败，
    ``asyncio.timeout`` 管**整次探测的墙钟上限**。只有后者能真正兑现「单次探测不超过
    ``settings.endpoint_probe_timeout``」——分段超时管的是「两次读之间」，滴答式上游可以
    逐段续命，把一次人工操作拖成分钟级。

    地址无法解析（端口非数字、URL 括坏等）抛 422 而非 500：这是入参问题，与协议未知
    同类。解析发生在两处、抛两种异常，分别拦——URL 规则层 urlsplit 抛裸 ValueError
    （构造期），httpx.InvalidURL 也不是 HTTPError 子类（发请求时）。
    """
    try:
        url = _probe_url(target)
        request_args = _probe_request(target)
    except ValueError as e:
        raise LLMPodValidationError(f"端点地址无法解析（api_base={target.api_base!r}）：{e}") from e
    limit = _PROBE_BODY_BYTES
    if target.operation in IMAGE_OPERATIONS:
        limit = 16 * 1024 * 1024
    elif target.operation == OPENAI_AUDIO_SPEECH:
        limit = 4 * 1024 * 1024
    started = time.perf_counter()
    try:
        async with asyncio.timeout(settings.endpoint_probe_timeout):
            async with httpx.AsyncClient(timeout=settings.endpoint_probe_timeout) as client:
                # 流式收体并设字节上限：非流式 post 会把整个响应体物化进内存，错配地址
                # （文件服务/模型 blob/解压炸弹）在墙钟内可轻松灌满管理端内存；上限取
                # 判据所需的解析余量，超了就当「不像最小探测应答」处理
                chunks: list[bytes] = []
                received = 0
                overflow = False
                async with client.stream("POST", url, **request_args) as resp:
                    mime = resp.headers.get("content-type", "").partition(";")[0].strip().lower()
                    async for chunk in resp.aiter_bytes():
                        received += len(chunk)
                        if received > limit:
                            overflow = True
                            break
                        chunks.append(chunk)
                    body_bytes = b"".join(chunks)
                    status_code = resp.status_code
    except httpx.InvalidURL as e:
        raise LLMPodValidationError(f"端点地址无法解析（api_base={target.api_base!r}）：{e}") from e
    except httpx.TimeoutException as e:
        # httpx 的分段超时（连接/读/写）与墙钟超时同一口径归「探测超时」：归连接失败
        # 会让 422 标题说连接失败、细节说超时，自相矛盾
        return EndpointProbeResult(
            healthy=False,
            url=url,
            detail=f"探测超时（超过 {settings.endpoint_probe_timeout:g}s，{type(e).__name__}）",
            elapsed_ms=_ms(started),
        )
    except TimeoutError:
        return EndpointProbeResult(
            healthy=False,
            url=url,
            detail=f"探测超时（超过 {settings.endpoint_probe_timeout:g}s）",
            elapsed_ms=_ms(started),
        )
    except httpx.HTTPError as e:
        return EndpointProbeResult(healthy=False, url=url, detail=_exc_detail(e), elapsed_ms=_ms(started))

    elapsed_ms = _ms(started)
    text = body_bytes[:_DETAIL_BYTES].decode("utf-8", "replace")
    if 200 <= status_code < 300 and not overflow:
        if not _valid_probe_response(target.operation, mime, body_bytes):
            return EndpointProbeResult(
                healthy=False, url=url, status_code=status_code, detail=_clamp(text), elapsed_ms=elapsed_ms
            )
        return EndpointProbeResult(healthy=True, url=url, status_code=status_code, elapsed_ms=elapsed_ms)
    if overflow:
        # 超字节上限的响应不是最小探测应答该有的形状（错配地址指向文件服务/大 blob）；
        # 流式收体即断，整包从未进内存。status_code 置 None：这是**我方的体量判据**
        # 不是上游的拒绝应答，/test 的写回条件（上游真的应答过）不该把它当 down 依据
        reason = "不是最小 chat 应答的形状" if target.operation == OPENAI_CHAT else "无法验证探测结果"
        return EndpointProbeResult(
            healthy=False,
            url=url,
            detail=f"响应体超过 {limit} 字节，{reason}",
            elapsed_ms=elapsed_ms,
        )
    return EndpointProbeResult(
        healthy=False, url=url, status_code=status_code, detail=_clamp(text), elapsed_ms=elapsed_ms
    )


async def ensure_reachable(
    target: ProbeTarget,
    *,
    stored: ProbeTarget | None = None,
    skip_probe: bool = False,
) -> bool:
    """接入/编辑前置闸门：探测不通即 422，调用方据此**不落库**（行未被触碰）。

    返回**本次是否真的探过并通过**（False = 被下面三档跳过；不通则抛异常，不会返回
    False）——即「这份配置此刻被上游验证过」。调用方据此把该行健康拨回 healthy：配置被
    探通就说明它此刻真能用，不必等下一次调用去自愈。

    三档跳过集中在此一处，路由层不必各自记得：

    - 全局开关 ``settings.endpoint_probe_enabled``：容器无外网出口时所有外部端点都登记
      不进来，留一个整体兜底；
    - 请求体 ``skip_probe``：逐条放行；
    - ``stored`` 与 ``target`` 相等：连接配置没变。编辑弹窗每次提交都回传 api_base /
      path / name，按「字段有没有传」判定会让每次改名都插一次上游往返，上游抖动时连
      改名都被 422 拦住；而「启用/停用」开关也走 update 接口，那样连停用一个端点都得
      上游当场通得过。故按**值**比较，而非按字段出现与否。
    """
    if not settings.endpoint_probe_enabled or skip_probe:
        return False
    if target.matches(stored):
        return False
    result = await probe_endpoint(target)
    if not result.healthy:
        raise LLMPodValidationError(_reject_message(result))
    return True


def _probe_url(target: ProbeTarget) -> str:
    """探测地址：与真实转发同一份 URL 规则（responses 面恒走标准路径不消费行 path——
    行 path 属于主面，见网关 base.face_url；其余面登记了主路径走主路径、否则接面缺省）。

    缺省主路径表与网关适配器同值，由 tests/unit/test_endpoint_probe.py 的一致性守卫
    对着适配器本体锁住——探的地址一旦与真实流量分叉，「探 A 的结论写去 B 的健康」就回来了。

    面未知或面与族不符（含空串，如 ``/test`` 既不给 ``endpoint_id`` 又不给 ``protocol``，
    此时族为空串、与任何面的族段都不匹配）时**抛错而非回落 chat**：静默按 chat 探一个
    声明了别的面的端点，探的是错地址，结论要么是假健康、要么是假 422——正是本能力
    要消灭的那类信号。这是本模块唯一的「入参问题」抛错。
    """
    default_path = _FACE_PATH.get(target.operation)
    if default_path is None or target.operation.split(".", 1)[0] != target.protocol:
        raise LLMPodValidationError(
            f"无法推导探测地址：探测面 {target.operation!r} 与协议族 {target.protocol!r} 不符"
            f"（面应为 {' / '.join(sorted(_FACE_PATH))} 且族段一致）"
        )
    if target.operation in (OPENAI_RESPONSES, OPENAI_AUDIO_SPEECH, *IMAGE_OPERATIONS, *TRANSCRIPTION_OPERATIONS):
        return face_url(_route_target(target), default_path)
    if target.operation == ANTHROPIC_COUNT_TOKENS:
        return resolve_url(_route_target(target), default_path, sub_path="/count_tokens")
    return resolve_url(_route_target(target), default_path)


def _route_target(target: ProbeTarget) -> RouteTarget:
    """探测用的 RouteTarget：只为复用网关 ``resolve_url`` 的 URL 规则（只此一个查询出口）。

    weight / priority / engine_type / endpoint_id 与 URL 推导无关，填中性值；探测不产用量、
    不落 request_log。刻意**不改** ``resolve_url`` 的签名（收窄成 ``(api_base, path, ...)``
    确实更贴切，但那是网关的公共 API、别人在用），代价就是这里多一个只填了 URL 相关字段的
    对象——比在管理端自己拼一遍 URL、与真实转发各演一套要安全。
    """
    return RouteTarget(
        endpoint_id=0,
        deployment_id=None,
        api_base=target.api_base,
        path=target.path,
        served_model=target.served_model,
        engine_type="external",
        weight=0,
        priority=0,
        protocol=target.protocol,
        api_key=target.api_key,
    )


def _probe_wav() -> bytes:
    """一秒单声道静音，走真实音频上传协议。"""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(bytes(32000))
    return output.getvalue()


def _probe_request(target: ProbeTarget) -> dict:
    """构造 httpx 参数。表单的 Content-Type 由 httpx 生成，保留 boundary。"""
    model = target.served_model
    op = target.operation
    if op in TRANSCRIPTION_OPERATIONS:
        return {
            "data": {"model": model, "response_format": "json"},
            "files": {"file": ("probe.wav", _probe_wav(), "audio/wav")},
            "headers": bearer_auth_headers(target.api_key),
        }
    if op == OPENAI_IMAGES_EDITS:
        return {
            "data": {"model": model, "prompt": "Add a white dot", "n": "1"},
            "files": {"image": ("probe.png", _PROBE_PNG, "image/png")},
            "headers": bearer_auth_headers(target.api_key),
        }

    headers = bearer_headers(target.api_key)
    if op == OPENAI_AUDIO_SPEECH:
        body = {"model": model, "input": _PROBE_PROMPT, "response_format": "wav"}
        if settings.endpoint_probe_voice:
            body["voice"] = settings.endpoint_probe_voice
    elif op == OPENAI_IMAGES_GENERATIONS:
        body = {"model": model, "prompt": "A white dot", "n": 1}
    elif op == OPENAI_RESPONSES:
        body = {"model": model, "input": _PROBE_PROMPT, "max_output_tokens": 16}
    elif op == OPENAI_EMBEDDINGS:
        body = {"model": model, "input": _PROBE_PROMPT}
    elif op == OPENAI_RERANK:
        body = {"model": model, "query": _PROBE_PROMPT, "documents": [_PROBE_PROMPT]}
    else:
        body = {"model": model, "messages": [{"role": "user", "content": _PROBE_PROMPT}]}
        if target.protocol == "anthropic":
            if op == ANTHROPIC_MESSAGES:
                body["max_tokens"] = 1
            headers = {"content-type": "application/json", "anthropic-version": _ANTHROPIC_VERSION}
            if target.api_key:
                headers["x-api-key"] = target.api_key
    return {"content": json_payload(body), "headers": headers}


def _valid_probe_response(operation: str, mime: str, content: bytes) -> bool:
    if operation == OPENAI_AUDIO_SPEECH:
        try:
            validate_speech_response(mime, content)
        except InvalidSpeechResponse:
            return False
        if mime == "application/octet-stream" or not mime:
            return content.startswith(b"RIFF") and content[8:12] == b"WAVE"
        return True
    try:
        body = json.loads(content)
    except (ValueError, RecursionError):
        return False
    if operation in TRANSCRIPTION_OPERATIONS:
        return is_transcription_result(body)
    if operation in IMAGE_OPERATIONS:
        if not isinstance(body, dict) or body.get("error") is not None:
            return False
        data = body.get("data")
        return isinstance(data, list) and any(has_image(item) for item in data)
    return True


def _reject_message(result: EndpointProbeResult) -> str:
    """422 文案：探的地址 + 上游原话（不翻译，运维要看到上游怎么说的）。

    超时单列：它混不进「HTTP 状态码」也混不进「连接失败」（detail 写着探测超时），
    归到连接失败会让标题与细节自相矛盾，把运维的注意力引去查 DNS/网络。
    """
    if result.status_code:
        where = f"{result.url} → HTTP {result.status_code}"
    elif result.detail and (result.detail.startswith("探测超时") or result.detail.startswith("响应体超过")):
        # 「响应体超上限」也是上游已应答的结论（地址指到了文件服务/大 blob 一类），
        # 归连接失败同样自相矛盾
        where = f"{result.url} → 响应异常"
    else:
        where = f"{result.url} → 连接失败"
    return f"端点探测未通过（{where}）：{result.detail or '（上游未返回内容）'}"


def _exc_detail(e: httpx.HTTPError) -> str:
    """连接类失败的原文，带异常类名。

    类名不是分类层：``ConnectTimeout`` 与 ``ConnectError`` 的 ``str`` 都可能为空，只靠
    message 会得到一片空白，运维分不出「DNS 解析不了」与「TCP 连不上」。
    """
    text = str(e)
    return _clamp(f"{type(e).__name__}: {text}" if text else type(e).__name__)


def _clamp(text: str) -> str:
    text = text.strip()
    return text if len(text) <= _DETAIL_LIMIT else text[:_DETAIL_LIMIT] + "…"


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


async def fetch_upstream_models(*, protocol: str, api_base: str, api_key: str | None) -> list[str]:
    """向上游 ``GET {api_base}/models`` 拉模型清单，返回去重排序后的模型 id。

    前端「填完 Key/地址 → 多选模型」的发现出口（/admin/endpoints/models）与批量
    登记的成员资格校验（ensure_models_present）共用本函数。入参只有连接三元组：
    清单发现发生在端点登记之前，没有 path / served_model 可言。

    清单地址固定 ``normalize_api_base(api_base) + "/models"``（openai/anthropic
    两协议同形），**不走** ``resolve_url``：端点登记的 ``path`` 是 chat 主路径
    （如 chat/completions），拿它拼 /models 会拼出错误地址。

    失败（非 2xx / 连不上 / 超时 / 非 JSON / 形状不对 / 体超限）抛 422：中文标题 +
    上游原文，与探测闸门同款表达。上游返回空清单是如实回答，返回 ``[]``。连接
    分段超时与墙钟双层时限同 ``probe_endpoint``（同 ``settings.endpoint_probe_timeout``）。
    """
    try:
        url = normalize_api_base(api_base).rstrip("/") + "/models"
    except ValueError as e:
        raise LLMPodValidationError(f"端点地址无法解析（api_base={api_base!r}）：{e}") from e
    params = {"limit": _ANTHROPIC_MODELS_LIMIT} if protocol == "anthropic" else None
    try:
        async with asyncio.timeout(settings.endpoint_probe_timeout):
            async with httpx.AsyncClient(timeout=settings.endpoint_probe_timeout) as client:
                # 流式收体并设字节上限（同 probe_endpoint 的防灌内存口径）
                chunks: list[bytes] = []
                received = 0
                overflow = False
                headers = _models_headers(protocol=protocol, api_key=api_key)
                async with client.stream("GET", url, params=params, headers=headers) as resp:
                    async for chunk in resp.aiter_bytes():
                        received += len(chunk)
                        if received > _MODELS_BODY_BYTES:
                            overflow = True
                            break
                        chunks.append(chunk)
                    body_bytes = b"".join(chunks)
                    status_code = resp.status_code
    except httpx.InvalidURL as e:
        raise LLMPodValidationError(f"端点地址无法解析（api_base={api_base!r}）：{e}") from e
    except httpx.TimeoutException as e:
        raise _fetch_fail(
            f"{url} → 拉取超时", f"超过 {settings.endpoint_probe_timeout:g}s（{type(e).__name__}）"
        ) from e
    except TimeoutError as e:
        raise _fetch_fail(f"{url} → 拉取超时", f"超过 {settings.endpoint_probe_timeout:g}s") from e
    except httpx.HTTPError as e:
        raise _fetch_fail(f"{url} → 连接失败", _exc_detail(e)) from e

    text = body_bytes[:_DETAIL_BYTES].decode("utf-8", "replace")
    if 200 <= status_code < 300 and not overflow:
        try:
            payload = json.loads(body_bytes)
        except ValueError:
            raise _fetch_fail(f"{url} → 响应异常", f"响应体不是 JSON：{_clamp(text)}") from None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise _fetch_fail(f"{url} → 响应异常", '响应体缺少 data 数组（应为形如 {"data": [{"id": ...}]} 的对象）')
        # 条目缺 id / id 非字符串的跳过（个别网关混入杂项条目），全缺才算形状不对
        ids: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if isinstance(model_id, str) and model_id:
                ids.add(model_id)
        if data and not ids:
            raise _fetch_fail(f"{url} → 响应异常", "data 数组里解析不出任何模型 id（条目均缺少字符串 id）")
        return sorted(ids)
    if overflow:
        raise _fetch_fail(f"{url} → 响应异常", f"响应体超过 {_MODELS_BODY_BYTES} 字节，不是模型清单的形状")
    raise _fetch_fail(f"{url} → HTTP {status_code}", _clamp(text))


def _models_headers(*, protocol: str, api_key: str | None) -> dict:
    """模型清单请求的鉴权头。

    anthropic 三行规则与 ``_probe_request`` 同款（共用 ``_ANTHROPIC_VERSION``，
    抄错守卫测试会红）；openai 系复用网关 ``bearer_headers``——GET 请求多带的
    content-type 无害，Bearer 规则只维护网关这一份。
    """
    if protocol == "anthropic":
        headers = {"anthropic-version": _ANTHROPIC_VERSION}
        if api_key:
            headers["x-api-key"] = api_key
        return headers
    return bearer_headers(api_key)


async def ensure_models_present(
    *,
    protocol: str,
    api_base: str,
    api_key: str | None,
    served_models: list[str],
    skip_probe: bool = False,
) -> None:
    """登记的成员资格闸门：拉一次上游清单，请求的模型缺任何一个即 422。

    调用方传**未被 chat 探测覆盖的模型**（登记路由只对第一个模型做 chat 强验证，
    其余模型的存在性由这里把关）；空清单直接返回（单条登记没有其余模型，不发
    这次 ``GET /models``）。跳过条件与 ``ensure_reachable`` 的前两档同源、也集中
    在本模块：全局 ``settings.endpoint_probe_enabled`` 或请求体 ``skip_probe``。
    """
    if not served_models:
        return
    if not settings.endpoint_probe_enabled or skip_probe:
        return
    upstream_models = await fetch_upstream_models(protocol=protocol, api_base=api_base, api_key=api_key)
    missing = sorted(set(served_models) - set(upstream_models))
    if missing:
        raise LLMPodValidationError(f"上游模型清单中没有以下模型：{'、'.join(missing)}")


def _fetch_fail(where: str, detail: str | None) -> LLMPodValidationError:
    """清单拉取失败的 422：失败位置 + 上游原文/异常文案（口径同 ``_reject_message``）。"""
    return LLMPodValidationError(f"上游模型清单拉取失败（{where}）：{detail or '（上游未返回内容）'}")
