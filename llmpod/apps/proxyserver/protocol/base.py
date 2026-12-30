"""协议层抽象：抽象基类 + 转发结果类型 + 共享工具。

每个协议（openai chat / embeddings / anthropic messages / responses / rerank）实现一个
``ProtocolAdapter`` 子类，把协议专属逻辑收口到实现类：

- 转发参数：model 别名 → served_model、流式注入；
- 响应整形：model 回写别名、全量透传（不剔除上游字段）、SSE 重序列化；
- usage/文本提取：从非流式 body 与流式逐事件中抽出 usage 增量与文本增量，
  产出到 ``ForwardResult`` / ``StreamEvent``，路由层零协议知识。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic_core import PydanticSerializationError, to_json

from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.config.settings import settings
from llmpod.apps.proxyserver.encoding import lenient_utf8
from llmpod.core.engine_http import EngineHTTPClient

# 客户端入站头中需要原样转交给上游的 allowlist。anthropic-version / anthropic-beta
# 是客户端与上游的能力协商（prompt caching、1M 上下文等 beta），网关替客户端定死
# 版本会让这些能力静默失效、长上下文请求可能被上游 400。鉴权等其余头不透传。
PASSTHROUGH_HEADERS: tuple[str, ...] = ("anthropic-version", "anthropic-beta")


class UpstreamResponseError(Exception):
    """HTTP 成功，响应体明确报告失败。没有可靠的状态码时保留未知。"""

    def __init__(self, message: str, upstream_status: int | None = None):
        super().__init__(message[:300])
        self.upstream_status = upstream_status


def is_error_payload(payload: object) -> bool:
    """仅检查协议外层的失败标志，不扫描模型输出、工具参数或错误文案。"""
    if not isinstance(payload, dict):
        return False
    error = payload.get("error")
    return (
        (error is not None and error is not False)
        or payload.get("type") == "error"
        or payload.get("object") == "error"
        or payload.get("status") == "failed"
        or payload.get("success") is False
    )


def _error_status(payload: dict) -> int | None:
    error = payload.get("error")
    detail = error if isinstance(error, dict) else {}
    for obj in (detail, payload):
        for code in (obj.get("status_code"), obj.get("status"), obj.get("code")):
            if isinstance(code, str) and len(code) == 3 and code.isascii() and code.isdigit():
                code = int(code)
            if isinstance(code, int) and 400 <= code <= 599:
                return code
    for kind in (detail.get("code"), detail.get("type"), payload.get("code"), payload.get("type")):
        if kind in ("invalid_request_error", "context_length_exceeded", "content_policy_violation"):
            return 400
        if kind in ("rate_limit_error", "rate_limit_exceeded"):
            return 429
    return None


def _error_message(payload: dict, fallback: str) -> str:
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("type")
    else:
        message = error or payload.get("message")
    return message[:300] if isinstance(message, str) and message else fallback


def raise_for_payload_error(payload: object) -> None:
    if isinstance(payload, dict) and is_error_payload(payload):
        raise UpstreamResponseError(_error_message(payload, "upstream error"), _error_status(payload))


def parse_error_event(data: str) -> dict:
    """具名 error 事件也可能直接携带纯文本。"""
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        payload = None
    return payload if isinstance(payload, dict) else {"message": data}


@dataclass(slots=True)
class StreamEvent:
    """流式响应中的一个事件：待转发的帧 + 本事件携带的 usage/文本增量。

    ``wire`` 不限 SSE——裸音频字节流（speech 的 stream_format=audio）按原始
    chunk 作 wire，转发侧原样写出。
    """

    wire: bytes  # 待转发的帧（SSE 帧含换行；裸流为原始字节块）
    usage: dict | None = None  # 本事件 usage 增量（合并由 inference_handler 层做）
    text: str | None = None  # 本事件文本增量（日志还原 body 用）
    billable_text: str | None = None  # 非展示文本（工具参数/思考内容）也须计入断流估算
    upstream_error: str | None = None  # SSE 流内错误（HTTP 状态已是 200）
    # 结束原因（openai ``finish_reason`` / anthropic ``stop_reason``），原样保留不归一：
    # 只有收尾帧带值，取值翻译（哪个值算「被输出上限截断」）由查询侧一处负责。
    finish_reason: str | None = None
    # 下一条完整 data 帧已在同一上游块内。下游可合并写入，不用等待网络。
    more_buffered: bool = False
    upstream_status: int | None = None  # 流内错误携带的状态码，与 SSE 的 HTTP 200 分开
    reasoning: str | None = None  # 快照用的思考文本，已包含在 billable_text 中，不重复计量

    @classmethod
    def from_error(
        cls,
        wire: bytes,
        payload: dict,
        *,
        fallback: str = "upstream stream error",
        usage: dict | None = None,
        finish_reason: str | None = None,
    ) -> StreamEvent:
        return cls(
            wire=wire,
            usage=usage,
            finish_reason=finish_reason,
            upstream_error=_error_message(payload, fallback),
            upstream_status=_error_status(payload),
        )


@dataclass
class UploadPart:
    """入站 multipart 的一个文件件：表单字段名 + 原文件名 + 类型 + 字节。

    转发侧按 (field_name, (filename, data, content_type)) 重建 multipart，
    方括号字段名（``image[]`` 等）原样保留——上游靠它区分单文件与文件数组。
    """

    field_name: str
    filename: str | None
    content_type: str | None
    data: bytes


@dataclass
class ForwardResult:
    """一次转发的完整结果：非流式 body / 流式事件迭代器 / 二进制 raw，三选一。

    raw 承载非 JSON 响应（TTS 二进制音频、images 的 file 模式、STT 的
    text/srt/vtt 纯文本）：原始字节 + 上游 Content-Type 原样透传，无 model
    字段可回写（响应体与头都没有 model）。raw_headers 携带须随体透传的头
    （Content-Disposition 等），鉴权类头不带。
    """

    body: dict | None = None  # 非流式整形后响应体（dict 形态）
    stream: AsyncIterator[StreamEvent] | None = None
    usage: dict | None = None  # 非流式 usage（= body 内 usage 或计量头合成）
    finish_reason: str | None = None  # 非流式结束原因（流式逐事件带）
    raw: bytes | None = None  # 非流式二进制/纯文本响应字节
    raw_content_type: str | None = None  # raw 的 Content-Type（透传上游值）
    raw_headers: dict[str, str] | None = None  # raw 随体透传的响应头
    # 流式响应的媒体类型：None = SSE 惯例 text/event-stream；裸音频流按上游
    # Content-Type 透传（audio/pcm 等）
    stream_media_type: str | None = None


def collect_passthrough_headers(headers) -> dict[str, str]:
    """从入站请求头挑出 allowlist 内的头（PASSTHROUGH_HEADERS），供转发携带。

    返回空 dict 表示客户端没带任何协商头，适配器按协议缺省值出。重复头（如多个
    anthropic-beta）只取第一个——协商头带多值属罕见形态，不为此引入多值语义。
    """
    out: dict[str, str] = {}
    for name in PASSTHROUGH_HEADERS:
        value = headers.get(name)
        if value:
            out[name] = value
    return out


def json_payload(body: dict) -> bytes:
    """转发请求体序列化，配合 ``content=`` 使用（编码经 :func:`lenient_utf8`）。

    httpx 的 ``json=`` 走严格 utf-8 且不带 sort_keys：客户端 JSON 里的孤立代理项
    （``\\ud800`` 转义）解析回 str 后再交给它编码会抛 UnicodeEncodeError——坏输入
    在转发层被打成裸 500。键序保持客户端原样（排序是指纹口径，不是线上口径）。
    """
    try:
        return to_json(body)
    except PydanticSerializationError:
        return lenient_utf8(json.dumps(body, ensure_ascii=False, separators=(",", ":")))


def multipart_args(body: dict, files: list[UploadPart] | None) -> dict:
    """payload 字段集 + 文件件 → httpx 的 ``data``/``files`` 入参（dict 形态）。

    **必须走 dict 不能用 (name, value) 序列**：httpx 对序列形态的 data 走同步
    multipart 构建，AsyncClient 直接 RuntimeError；dict 值为 list 时展开成同名
    重复字段（``timestamp_granularities[]`` 两次出现即两个 part）。bool 值
    httpx 渲染为 "true"/"false"（OpenAI 表单惯例）。文件件字段名（含
    ``image[]`` 方括号形态）原样保留——上游靠它区分单文件与文件数组。

    两类键不进上游表单：``__`` 开头的管道自留键（multipart 落账的文件元信息）；
    ``vllm_xargs``（vLLM 私有扩展口，调用方自定义模型 API——传了原样落引擎
    会被上游按自己的 schema 消费，网关不代转）。
    """
    data: dict[str, object] = {}
    for key, value in body.items():
        if value is None or key.startswith("__") or key == "vllm_xargs":
            continue
        data[key] = value
    files_param = []
    for f in files or []:
        filename = f.filename or f.field_name
        content_type = f.content_type or "application/octet-stream"
        files_param.append((f.field_name, (filename, f.data, content_type)))
    return {"data": data, "files": files_param}


def rewrite_model_if_present(dumped: Any, alias_name: str) -> Any:
    """响应体带 model 字段才回写别名（STT 非流式与图片响应都没有该字段，加了反成形状变更）。"""
    if isinstance(dumped, dict) and isinstance(dumped.get("model"), str):
        return {**dumped, "model": alias_name}
    return dumped


def normalize_api_base(api_base: str, version_prefix: str = "/v1") -> str:
    """转发基址归一化：裸 host:port 补版本根，已含版本根或自定义路径不动。

    编排侧写的引擎 api_base 是裸 host:port（无 /v1）；外部登记端点习惯带
    https://api.openai.com/v1。两种写法归一到「带版本根」形态，供
    :func:`resolve_url` 在端点**未登记主路径**时接协议主路径
    （/chat/completions、/messages、/rerank）。
    自定义路径（反向代理 /api 等）视为已归一，原样保留。
    """
    parts = urlsplit(api_base)
    path = parts.path.rstrip("/")
    if path == "" or path == version_prefix:
        path = version_prefix
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def bearer_headers(api_key: str | None) -> dict:
    """openai 系鉴权头（openai chat/embeddings、rerank 供应商均走 Bearer）。

    自带 content-type：本模块的请求体统一走 :func:`json_payload`（``content=`` 传参，
    httpx 不再自动设置），头构建器把 JSON 声明一并收口，调用处不必各自记得补。
    """
    headers = {"content-type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def bearer_auth_headers(api_key: str | None) -> dict:
    """仅鉴权头（multipart 转发用），不带 content-type。

    multipart 请求的 content-type 必须由 httpx 按分界（boundary）自动生成——
    预先显式给出会覆盖掉 boundary 参数，上游解析直接失败。
    """
    if not api_key:
        return {}
    return {"Authorization": f"Bearer {api_key}"}


def resolve_url(target: RouteTarget, default_path: str, sub_path: str = "") -> str:
    """统一转发 URL 策略：端点登记的主路径优先；未登记才归一化 api_base 后接协议主路径。

    ``default_path`` 是**端点未登记主路径时**的协议缺省主路径（/chat/completions、
    /messages、/rerank）。它不是「任意后缀」——端点登记了主路径时该参数被完全忽略，
    传什么都不会出现在结果里。

    登记的主路径（本地部署按 category×protocol 派生、外部登记端点可自定义）视为该
    端点的完整地址：api_base 尾斜杠与主路径前导斜杠均可省略，拼接时统一补齐单个 /。

    主路径之下的子路径（如 /messages/count_tokens）走 ``sub_path``，**不要**把它并进
    ``default_path``：那样在端点登记了主路径的分支里会被整个丢掉，请求落到主端点
    （对 /messages 而言就是真跑一次生成）。斜杠归一由本函数统一收口。

    行 path 是**主面**的路径：与别的面共行的适配器（responses 与 chat 同属一个
    openai 族行）不得走本函数消费行 path——行 path 属于主面，错拿会把请求拼到主面
    地址上。这类适配器直接用 :func:`face_url` 按面派生。
    """
    if target.path:
        base = target.api_base.rstrip("/") + "/" + target.path.lstrip("/")
    else:
        base = normalize_api_base(target.api_base).rstrip("/") + default_path
    if not sub_path:
        return base
    return base.rstrip("/") + "/" + sub_path.lstrip("/")


def face_url(target: RouteTarget, face_path: str) -> str:
    """非主面的转发地址：恒走归一化 api_base + 面标准路径，不消费行 path。

    行 path 只描述主面（见 resolve_url）；非主面共行时（responses 挂在 openai 族
    行、主面是 chat）拿行 path 会拼错地址。自定义路径不支持非主面——标准路径即
    协议约定，罕见需求，明确不支持。
    """
    return normalize_api_base(target.api_base).rstrip("/") + face_path


async def iter_sse_frames(resp: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """SSE 以空行分帧，合并同一事件的多行 data。未结束的尾帧不计交付。"""
    event = ""
    lines = []
    async for line in resp.aiter_lines():
        if not line:
            if lines:
                yield event, "\n".join(lines)
            event, lines = "", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            lines.append(line[5:].lstrip())


async def eager_stream(gen: AsyncIterator[StreamEvent]) -> ForwardResult:
    """eager 取首事件：在 forward 返回前建立上游连接并校验响应头。

    流式契约的机制实现——连接期错误（DNS/拒连/上游 4xx 5xx）在此同步抛出，
    调用方的 failover 循环才能捕获并切换端点；首事件回填到迭代器头部，
    调用方语义不变。流式适配器统一经此包装，不各写一份。

    上游返回 200 但流为空（anthropic 无 [DONE] 尾哨兵）时，首个 ``__anext__`` 抛
    ``StopAsyncIteration``——退化为空流交由下游正常收尾（结算按 usage=None 全额退、
    空 body 返回），不升级成 500。
    """
    it = gen.__aiter__()
    try:
        first = await it.__anext__()
    except StopAsyncIteration:
        return ForwardResult(stream=_empty_stream())
    return ForwardResult(stream=_ChainedStream(first, it))


async def _empty_stream() -> AsyncIterator[StreamEvent]:
    """产出零事件的异步迭代器（eager_stream 空流分支复用）。"""
    if False:  # 使函数成为异步生成器（产出零事件）
        yield StreamEvent(wire=b"")


class _ChainedStream:
    """回放首帧。下游尚未开始迭代也能关闭已打开的上游连接。"""

    def __init__(self, first: StreamEvent, it: AsyncIterator[StreamEvent]):
        self.first: StreamEvent | None = first
        self.it: AsyncIterator[StreamEvent] | None = it

    def __aiter__(self):
        return self

    async def __anext__(self) -> StreamEvent:
        if self.first is not None:
            first, self.first = self.first, None
            return first
        if self.it is None:
            raise StopAsyncIteration
        try:
            return await anext(self.it)
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self):
        self.first = None
        it, self.it = self.it, None
        close = getattr(it, "aclose", None)
        if close is not None:
            await close()


class ProtocolAdapter(ABC):
    """协议适配器抽象基类。

    子类需实现：

    - ``protocol``：落账 request_log.protocol 字段（openai / anthropic / ...）
    - ``upstream_errors``：路由层捕获的上游异常族（按失败原因处理）
    - ``forward()``：转发 + 整形 + usage/文本提取，产出 ``ForwardResult``

    客户端复用（httpx 按 origin 池化）与 URL 解析已下沉到基类：
    ``get_client`` 默认返回进程级共享连接池，子类按需覆盖（如注入独立池的测试）；
    ``_url(target, default_path, sub_path)`` 解析主端点地址（登记主路径优先，否则归一化
    后接协议主路径），主路径之下的子端点由 ``sub_path`` 追加，见 :func:`resolve_url`。

    流式契约：``forward()`` 流式分支必须经 ``eager_stream`` 包装生成器——
    连接期错误在调用方同步抛出，failover 循环才能捕获切换；进入迭代后的
    错误由调用方收尾逻辑兜底。
    """

    protocol: str = ""
    # 上游失败通用异常族。是否影响端点健康由网关按失败原因判定。
    # 子类有专属异常时用 `+ (Xxx,)` 扩展即可。
    upstream_errors: tuple[type[Exception], ...] = (
        httpx.HTTPStatusError,
        httpx.RequestError,
        json.JSONDecodeError,
        UpstreamResponseError,
    )
    # 是否写 request_log 计量行（无 usage/计费语义的操作可关，如 count_tokens；
    # 关了也只关日志，计费走 held 独立判断——两者不是一回事）
    records_logs: bool = True
    # 流式正常收尾是否以「见过终态事件（finish_reason 帧）」为必要条件：无
    # [DONE] 尾哨兵的协议（anthropic messages / responses / speech 的 SSE 与
    # 裸音频流）干净 EOF 不足以证明正常完成，未见终态事件按 interrupted 计；
    # OpenAI Chat 由适配器自行检查 [DONE] 或 finish_reason。管道流式收尾
    # 读本标志判定，不枚举操作常量——新协议只声明自己的收尾语义。
    requires_terminal_event: bool = False

    @classmethod
    def get_client(cls, api_base: str | None = None, api_key: str | None = None):
        """默认共享连接池（httpx 内部按 origin 池化，跨端点复用）。"""
        return get_shared_client()

    def _url(self, target: RouteTarget, default_path: str, sub_path: str = "") -> str:
        """主端点地址；``sub_path`` 给主路径之下的子端点，拼接规则见 :func:`resolve_url`。"""
        return resolve_url(target, default_path, sub_path)

    @staticmethod
    def is_streaming(payload: dict) -> bool:
        """入站请求是否走流式转发（墙钟上限分档：TTFB 档 / 非流式整体档）。

        缺省按 JSON body 的 ``stream`` 标准字段判；speech 面另有
        ``stream_format`` 扩展字段（omni 语义：优先于 stream），由该面覆写。
        """
        return bool(payload.get("stream"))

    @abstractmethod
    async def forward(
        self,
        client,
        target: RouteTarget,
        *,
        alias_name: str,
        payload: dict,
        passthrough_headers: dict[str, str] | None = None,
        files: list[UploadPart] | None = None,
    ) -> ForwardResult:
        """转发请求并整形响应；流式/非流式由 payload 决定，二选一产出。

        ``passthrough_headers`` 是客户端入站头中的协商头子集（见
        :data:`PASSTHROUGH_HEADERS`，anthropic 系版本 / beta 头）；openai 系协议无
        对应语义，实现方可忽略该参数。``files`` 是 multipart 入站解析出的文件件
        （transcriptions / translations / images edits）；JSON 入站的操作恒 None。
        """
        raise NotImplementedError


_shared_client = None


def get_shared_client():
    """进程级共享 httpx 客户端（懒建；关闭后重建）；lifespan 收尾统一 aclose。

    超时四段取自 settings（见 upstream_*_timeout）：引擎不可达 → 连接超时快速失败；
    引擎「活着不回包」由更外层的首字节墙钟上限兜（inference_handler 的
    ``_forward_bounded``，httpx 本身没有独立的 TTFB 超时）。

    各端点共享总连接预算，按在途数分配到子池。流式请求占用到响应关闭。
    """
    global _shared_client

    if _shared_client is None or _shared_client.is_closed:
        _shared_client = EngineHTTPClient(
            capacity=settings.upstream_max_connections,
            timeout=httpx.Timeout(
                connect=settings.upstream_connect_timeout,
                read=settings.upstream_read_timeout,
                write=settings.upstream_write_timeout,
                pool=settings.upstream_pool_timeout,
            ),
        )
    return _shared_client


async def close_shared_clients() -> None:
    """关闭共享 httpx 连接池（进程退出前调用）。"""
    if _shared_client is not None and not _shared_client.is_closed:
        await _shared_client.aclose()
