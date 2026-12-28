"""OpenAI 音频族协议适配器：openai.audio_speech / audio_transcriptions / audio_translations。

上游事实（vLLM-Omni / SGLang-Omni，2026-12-09 源码核对）：

- transcriptions / translations 入站 multipart。出站：``json``（带 usage，时长
  口径 ``{type:"duration", seconds}``）/ ``verbose_json``（时长在顶层
  ``duration``）/ ``text``/``srt``/``vtt``（纯文本，使用媒体时长）/ 流式
  SSE。流式事件是 chat 式 ``transcription.chunk``（文本在
  ``choices[].delta.content``）——与 OpenAI 官方的 ``transcript.text.*`` 词汇
  不一致，网关在流上追加同内容的官方形状事件（见 ``_stream_transcription``；
  默认关，``stt_stream_mirror_enabled`` 开关）。
- speech 入站 JSON。出站三形态（``stream_format`` 优先于 ``stream``）：
  ``stream_format="audio"`` 裸音频字节流；``stream=true`` 或
  ``stream_format="sse"`` SSE 事件（``speech.audio.delta`` →
  ``speech.audio.done``，done 带 usage，与 OpenAI 官方事件形状一致）；否则
  二进制音频（计量走 ``X-VLLM-OMNI-*-TOKENS`` 响应头）。
- 响应只有流式 chunk 带 model 字段，其余形态（json / verbose_json / 二进制 /
  SSE 事件）都没有——回写只在字段存在时做，不存在即原样透传。

计量口径：STT 秒数归一进 usage 的 ``seconds`` 键（json 读 usage.seconds、
verbose_json 读顶层 duration）；TTS token 归一进 prompt/completion 键。计费
分支在 pricing（转写按秒、speech 走 token 双段）。
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, AsyncIterator

import httpx

from llmpod.apps.proxyserver.protocol.base import (
    ForwardResult,
    ProtocolAdapter,
    StreamEvent,
    UploadPart,
    bearer_auth_headers,
    bearer_headers,
    eager_stream,
    face_url,
    iter_sse_frames,
    json_payload,
    multipart_args,
    rewrite_model_if_present,
)
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.apps.proxyserver.usage_cache import upstream_metrics
from llmpod.config.settings import settings
from llmpod.core.encoding import lenient_utf8, parse_wire_json
from llmpod.tunnel.schemas.engine import AUDIO_INPUT_TOKENS, AUDIO_OUTPUT_TOKENS, AUDIO_TOTAL_TOKENS, AUDIO_TRUNCATED


def _transcription_usage(dumped: Any, *, stream: bool = False) -> dict | None:
    """保留引擎的 token 拆分，兼容 verbose_json 的顶层 duration。"""
    if not isinstance(dumped, dict):
        return None
    metrics = upstream_metrics(dumped.get("usage"))
    if "duration" in dumped:
        metrics.update(upstream_metrics({"duration": dumped["duration"]}))
    if not metrics:
        return None
    # 流式转写原本已将上游 token 纳入配额，非流式仅对账。两者均只按秒结算。
    result = {"upstream_usage": metrics}
    if stream:
        result.update({k: v for k, v in metrics.items() if k.endswith(("_tokens", "_details"))})
    seconds = metrics.get("seconds", metrics.get("duration"))
    if seconds is not None:
        result["seconds"] = seconds
    return result


def _speech_usage_of(usage: Any) -> dict | None:
    """SSE done 用量，保留上游计数并归一输入、输出键。"""
    usage = upstream_metrics(usage)
    if not usage:
        return None
    result = {k: v for k, v in usage.items() if k.endswith(("_tokens", "_details"))}
    result["upstream_usage"] = usage
    if "input_tokens" in usage:
        result["prompt_tokens"] = usage["input_tokens"]
    if "output_tokens" in usage:
        result["completion_tokens"] = usage["output_tokens"]
    if "total_tokens" not in result:
        result["total_tokens"] = result.get("prompt_tokens", 0) + result.get("completion_tokens", 0)
    return result


def _speech_header_usage(headers) -> dict | None:
    """二进制音频响应的计量头 → usage 形状（input/output 两头齐才采信）。

    缺头说明上游未实现计量（或非 omni 引擎，如 SGLang-Omni 不发这组私有头），
    返回 None——收尾结算按请求侧文本估算输入段兜底（输出段无信号记 0），
    宁缺勿造。头名是 omni 的扩展约定（``X-VLLM-OMNI-{INPUT,OUTPUT,TOTAL}-TOKENS``）。
    """

    def _int_header(name: str) -> int | None:
        raw = headers.get(name)
        if raw is None or len(raw) > 10 or not raw.isdecimal():
            return None
        value = int(raw)
        return value if value <= 2_147_483_647 else None

    inp = _int_header(AUDIO_INPUT_TOKENS)
    out = _int_header(AUDIO_OUTPUT_TOKENS)
    if inp is None or out is None:
        return None
    total = _int_header(AUDIO_TOTAL_TOKENS)
    upstream = {"input_tokens": inp, "output_tokens": out}
    if total is not None:
        upstream["total_tokens"] = total
    return {
        "upstream_usage": upstream,
        "prompt_tokens": inp,
        "completion_tokens": out,
        "total_tokens": total if total is not None else inp + out,
    }


def _chunk_delta(shaped: dict) -> tuple[str | None, bool]:
    """区分空文本（静音）与只声明了角色的帧。"""
    text = None
    finished = False
    for choice in shaped.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("content"), str):
            text = text or delta["content"]
        if choice.get("finish_reason") == "stop":
            finished = True
    return text, finished


# 纯文本响应的 Content-Type 基型集合（STT 的 text/srt/vtt）：无结构可整、无
# model 可写，走 raw 透传
_PLAIN_TEXT_CONTENT_TYPES = frozenset({"text/plain", "text/x-srt", "application/x-subrip", "text/vtt"})


def _is_plain_text(content_type: str | None) -> bool:
    if not content_type:
        return False
    return content_type.split(";")[0].strip().lower() in _PLAIN_TEXT_CONTENT_TYPES


class InvalidTranscriptionResponse(ValueError):
    """HTTP 成功但转写服务返回错误或空事件流。"""


def is_audio_error(body: object) -> bool:
    if not isinstance(body, dict):
        return False
    return (
        body.get("error") is not None
        or body.get("type") == "error"
        or body.get("object") == "error"
        or body.get("success") is False
        or (body.get("detail") is not None and "text" not in body and body.get("success") is not True)
    )


def is_transcription_result(body: object) -> bool:
    """允许静音产生的空文本，要求转写 JSON 包含文本字段且没有错误标志。"""
    return isinstance(body, dict) and isinstance(body.get("text"), str) and not is_audio_error(body)


def _json_object(data: bytes | bytearray) -> dict | None:
    """识别错标为文本或音频的完整 JSON 对象，不能仅凭首字节拒绝 PCM。"""
    if not data.lstrip().startswith(b"{") or not data.rstrip().endswith(b"}"):
        return None
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


class TranscriptionsAdapter(ProtocolAdapter):
    """转写/翻译适配：两面请求响应形状同构，URL 与镜像资格差异由构造参数带入。

    translations 不镜像（OpenAI 无官方流式转写翻译词汇，无镜像目标）；
    transcriptions 镜像资格在这里声明，运行时开关在 ``forward`` 读 settings
    （``stt_stream_mirror_enabled``，默认关）。
    """

    protocol = "openai"
    upstream_errors = ProtocolAdapter.upstream_errors + (InvalidTranscriptionResponse,)
    requires_terminal_event = True

    def __init__(self, *, face_path: str, mirror_eligible: bool):
        self._face_path = face_path
        self._mirror_eligible = mirror_eligible

    async def forward(
        self,
        client: httpx.AsyncClient,
        target: RouteTarget,
        *,
        alias_name: str,
        payload: dict,
        passthrough_headers: dict[str, str] | None = None,
        files: list[UploadPart] | None = None,
    ) -> ForwardResult:
        url = face_url(target, self._face_path)
        headers = bearer_auth_headers(target.api_key)
        body = dict(payload)
        body["model"] = target.served_model
        if body.get("stream"):
            mirror = self._mirror_eligible and settings.stt_stream_mirror_enabled
            return await eager_stream(
                self._stream_transcription(client, url, body, files, headers, alias_name, mirror=mirror)
            )
        resp = await client.post(url, **multipart_args(body, files), headers=headers)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        if _is_plain_text(content_type):
            obj = _json_object(resp.content)
            if not resp.content.strip() or (obj is not None and not is_transcription_result(obj)):
                raise InvalidTranscriptionResponse("no upstream transcription")
            if (
                obj is not None
                and target.deployment_id
                and target.engine_type == "vllm"
                and body.get("response_format") == "text"
            ):
                # 部分 vLLM 版本接受 text 却仍返回 JSON 信封，且 Content-Type 标成纯文本。
                return ForwardResult(
                    raw=lenient_utf8(obj["text"]),
                    raw_content_type="text/plain",
                    usage=_transcription_usage(obj),
                )
            # 纯文本响应没有上游用量，结算时使用解析出的媒体时长。
            return ForwardResult(raw=resp.content, raw_content_type=content_type)
        dumped = parse_wire_json(resp.content, cache_keys=True)
        if not is_transcription_result(dumped):
            raise InvalidTranscriptionResponse("upstream transcription failed")
        usage = _transcription_usage(dumped)
        # 部分 vLLM 版本接受 text 却仍返回 JSON 信封。只对已校验的转写结果解包，保留用量。
        if target.deployment_id and target.engine_type == "vllm" and body.get("response_format") == "text":
            return ForwardResult(raw=lenient_utf8(dumped["text"]), raw_content_type="text/plain", usage=usage)
        return ForwardResult(body=rewrite_model_if_present(dumped, alias_name), usage=usage)

    async def _stream_transcription(
        self,
        client: httpx.AsyncClient,
        url: str,
        body: dict,
        files: list[UploadPart] | None,
        headers: dict,
        alias_name: str,
        *,
        mirror: bool,
    ) -> AsyncIterator[StreamEvent]:
        """转写流式：上游事件逐帧透传（chunk 回写 model 别名），镜像开则追加官方形状事件。

        镜像只补「无 ``type`` 字段」的上游事件——diarized 路径（vLLM 新流式）
        发的已是官方形状 ``transcript.text.*``，再补就是重复；镜像终态
        ``done`` 也只在上游确有 chat 式事件时补（diarized 流自带 done，再补
        就是重复的空 done）。镜像事件全部**追加**：不改不删不重排上游帧；
        ``transcript.text.done``（累积全文 + usage 照抄）在流末、[DONE] 哨兵
        之前发出。计费不依赖镜像，照读上游事件的 usage（官方形状事件带的
        usage 同样采集——diarized 流的 done 事件是唯一计费信号）。
        """
        parts: list[str] = []
        usage: dict | None = None
        saw_chat_style = False
        saw_event = False
        saw_text = False
        finished = False
        async with client.stream("POST", url, **multipart_args(body, files), headers=headers) as resp:
            if resp.is_error:
                # 错误体在流关闭前读入缓存（同 chat 面：raise 后再读会
                # ResponseNotRead，错误落账与上游 4xx 透传原因都拿不到）
                await resp.aread()
            resp.raise_for_status()
            async for event, data in iter_sse_frames(resp):
                if data.strip() == "[DONE]":
                    finished = finished or saw_text
                    break
                saw_event = True
                prefix = f"event: {event}\n" if event else ""
                if event == "error":
                    # 具名错误事件的内容也可能是纯文本。
                    lines = data.replace("\n", "\ndata: ")
                    wire = f"{prefix}data: {lines}\n\n"
                    yield StreamEvent(wire=lenient_utf8(wire), upstream_error=data or "error")
                    return
                parsed = json.loads(data)
                if is_audio_error(parsed):
                    yield StreamEvent(
                        wire=lenient_utf8(f"{prefix}data: {json.dumps(parsed, ensure_ascii=False)}\n\n"),
                        upstream_error=str(parsed.get("error") or parsed.get("message") or "error"),
                    )
                    return
                raw = parsed.get("usage") if isinstance(parsed, dict) else None
                if isinstance(raw, dict):
                    usage = {**(usage or {}), **raw}
                # 管道接收汇总用量；镜像与客户端事件只包含上游原始字段。
                metered = None
                if isinstance(parsed, dict) and (isinstance(raw, dict) or "duration" in parsed):
                    metered = _transcription_usage({**parsed, "usage": usage}, stream=True)
                if not isinstance(parsed, dict) or "type" in parsed or event.startswith("transcript.text."):
                    text = None
                    if isinstance(parsed, dict):
                        kind = parsed.get("type") or event
                        if kind == "transcript.text.delta":
                            text = parsed.get("delta")
                        elif kind in ("transcript.text.segment", "transcript.text.done"):
                            text = parsed.get("text")
                        if isinstance(text, str):
                            saw_text = saw_text or bool(text)
                            if kind == "transcript.text.done":
                                finished = True
                    yield StreamEvent(
                        billable_text=text if isinstance(text, str) else None,
                        wire=lenient_utf8(f"{prefix}data: {json.dumps(parsed, ensure_ascii=False)}\n\n"),
                        usage=metered,
                    )
                    continue
                shaped = {**parsed, "model": alias_name}
                text, stop = _chunk_delta(shaped)
                saw_chat_style = saw_chat_style or text is not None
                saw_text = saw_text or bool(text)
                if stop and saw_chat_style:
                    finished = True
                yield StreamEvent(
                    wire=lenient_utf8(f"{prefix}data: {json.dumps(shaped, ensure_ascii=False)}\n\n"),
                    usage=metered,
                    text=text,
                )
                if mirror and text:
                    parts.append(text)
                    mirror_event = {"type": "transcript.text.delta", "delta": text}
                    yield StreamEvent(wire=lenient_utf8(f"data: {json.dumps(mirror_event, ensure_ascii=False)}\n\n"))
        if not saw_event:
            raise InvalidTranscriptionResponse("empty upstream transcription stream")
        if not finished:
            # 元数据或半截文本后直接 EOF，不能补造成功终态并按整段媒体收费。
            return
        if mirror and saw_chat_style:
            # 镜像终态只在上游确有 chat 式（无 type 字段）事件时补：diarized 流
            # 自己发的已是官方形状 done，再补一个空文本 done 就是重复事件
            done: dict[str, Any] = {"type": "transcript.text.done", "text": "".join(parts)}
            if usage:
                done["usage"] = usage
            yield StreamEvent(wire=lenient_utf8(f"data: {json.dumps(done, ensure_ascii=False)}\n\n"))
        yield StreamEvent(wire=b"data: [DONE]\n\n", finish_reason="stop")


def has_local_audio_reference(payload: dict) -> bool:
    """语音克隆允许内联音频和网络 URL，禁止让租户通过 file: 读取推理主机文件。"""

    def local(value: Any) -> bool:
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, str) and item.lstrip()[:5].lower() == "file:":
                return True
        return False

    if local(payload.get("ref_audio")) or local(payload.get("ref_audio_2")):
        return True
    references = payload.get("references")
    return isinstance(references, list) and any(
        isinstance(ref, dict) and local(ref.get("audio_path")) for ref in references
    )


class InvalidSpeechResponse(ValueError):
    """上游 HTTP 成功但未返回音频。"""


def _check_speech_content_type(content_type: str) -> None:
    # 裸 PCM 没有文件标识。允许缺省类型和通用字节流，排除 JSON / 文本错误体。
    mime = content_type.partition(";")[0].strip().lower()
    if not mime.startswith("audio/") and mime not in ("", "application/octet-stream", "application/ogg"):
        raise InvalidSpeechResponse("expected audio from upstream")


def validate_speech_response(content_type: str, data: bytes) -> None:
    """合成只交付音频，任何完整 JSON 对象都不能按音频计费。"""
    _check_speech_content_type(content_type)
    if not data or _json_object(data) is not None:
        raise InvalidSpeechResponse("no upstream audio")
    # 标准 PCM WAV 的前 44 字节只有文件头，流式上游可能单独发送这一块。
    if len(data) <= 44 and data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        raise InvalidSpeechResponse("no upstream WAV samples")


_SPEECH_PREFIX_LIMIT = 8192


def _needs_speech_prefix(data: bytes | bytearray) -> bool:
    if len(data) <= 44 and b"RIFF".startswith(data[:4]):
        return True
    return data.isspace() or data.lstrip().startswith(b"{")


class SpeechAdapter(ProtocolAdapter):
    """语音合成适配（TTS）：三种出站形态见模块 docstring；计量 token 双段。"""

    protocol = "openai"
    upstream_errors = ProtocolAdapter.upstream_errors + (InvalidSpeechResponse,)
    # SSE 形态无 [DONE] 尾哨兵（终态信号是 speech.audio.done 事件）；裸音频流
    # 无终态事件——适配器在干净 EOF 后补空帧携带 stop。两种形态都靠
    # finish_reason 帧证明正常完成，未见即按中断计
    requires_terminal_event = True

    @staticmethod
    def is_streaming(payload: dict) -> bool:
        # omni 语义：stream_format 优先于 stream；audio/sse 两种流式形态对管道
        # 同属流式分档（占住连接、TTFB 墙钟按首帧算）
        return bool(payload.get("stream") or payload.get("stream_format"))

    async def forward(
        self,
        client: httpx.AsyncClient,
        target: RouteTarget,
        *,
        alias_name: str,
        payload: dict,
        passthrough_headers: dict[str, str] | None = None,
        files: list[UploadPart] | None = None,
    ) -> ForwardResult:
        url = face_url(target, "/audio/speech")  # 面路径不带版本根（face_url 侧已补 /v1）
        headers = bearer_headers(target.api_key)
        body = dict(payload)
        body["model"] = target.served_model
        # vllm_xargs 是 vLLM 私有扩展口（调用方自定义模型 API），不透传
        body.pop("vllm_xargs", None)
        if payload.get("stream_format") == "audio":
            # 裸音频流：媒体类型在上游响应头里（audio/pcm 等协商值），生成器在
            # 首事件前填 meta、eager_stream 返回后补进 ForwardResult（流式响应的
            # media_type 由管道按它构造 StreamingResponse，见 inference_handler）
            meta: dict[str, str] = {}
            result = await eager_stream(self._stream_raw_audio(client, url, body, headers, meta))
            result.stream_media_type = meta.get("content-type")
            return result
        if payload.get("stream") or payload.get("stream_format") == "sse":
            return await eager_stream(self._stream_speech_sse(client, url, body, headers))
        resp = await client.post(url, content=json_payload(body), headers=headers)
        resp.raise_for_status()
        validate_speech_response(resp.headers.get("content-type", ""), resp.content)
        truncated = resp.headers.get(AUDIO_TRUNCATED, "").strip().lower()
        # 二进制音频无 model 字段（体与头都没有）：原样透传
        return ForwardResult(
            raw=resp.content,
            raw_content_type=resp.headers.get("content-type", "application/octet-stream"),
            raw_headers={"X-Audio-Truncated": truncated} if truncated in {"true", "false"} else None,
            usage=_speech_header_usage(resp.headers),
        )

    async def _stream_speech_sse(
        self, client: httpx.AsyncClient, url: str, body: dict, headers: dict
    ) -> AsyncIterator[StreamEvent]:
        """speech SSE：事件与 OpenAI 官方形状一致，直接透传；done 带 usage（计费信号）。

        事件无 model 字段（delta/done 都没有），不回写。无 [DONE] 哨兵——
        EOF 即收尾，正常终止的标志是 done 事件（finish_reason 映射 stop，
        供流式收尾的 interrupted 判定用）。
        """
        async with client.stream("POST", url, content=json_payload(body), headers=headers) as resp:
            if resp.is_error:
                await resp.aread()
            resp.raise_for_status()
            saw_audio = False
            async for event, data in iter_sse_frames(resp):
                if data.strip() == "[DONE]":
                    break
                prefix = f"event: {event}\n" if event else ""
                lines = data.replace("\n", "\ndata: ")
                wire = lenient_utf8(f"{prefix}data: {lines}\n\n")
                if event in ("error", "speech.audio.error"):
                    yield StreamEvent(wire=wire, upstream_error=data or event)
                    return
                parsed = json.loads(data)
                if not isinstance(parsed, dict):
                    raise InvalidSpeechResponse("invalid speech event")
                etype = parsed.get("type") or event
                if is_audio_error(parsed) or etype == "speech.audio.error":
                    yield StreamEvent(
                        wire=wire, upstream_error=str(parsed.get("error") or parsed.get("message") or etype or "error")
                    )
                    return
                if etype == "speech.audio.delta":
                    audio = parsed.get("audio", parsed.get("delta"))
                    if isinstance(audio, str) and audio:
                        try:
                            base64.b64decode(audio, validate=True)
                        except ValueError as exc:
                            raise InvalidSpeechResponse("invalid speech audio delta") from exc
                        saw_audio = True
                if etype == "speech.audio.done":
                    if not saw_audio:
                        raise InvalidSpeechResponse("no audio in speech stream")
                    yield StreamEvent(
                        wire=wire,
                        usage=_speech_usage_of(parsed.get("usage")),
                        finish_reason="stop",
                    )
                    return
                # 首个有效音频块前不启动下游响应，避免空流或仅元数据时触发输入估算。
                if saw_audio:
                    yield StreamEvent(wire=wire)
            if not saw_audio:
                raise InvalidSpeechResponse("empty upstream speech stream")

    async def _stream_raw_audio(
        self, client: httpx.AsyncClient, url: str, body: dict, headers: dict, meta: dict
    ) -> AsyncIterator[StreamEvent]:
        """speech 裸音频流（stream_format=audio）：chunked 原始字节透传。

        wire 直接放原始块（StreamEvent 不限 SSE 帧，见 base.StreamEvent）。无
        计量信号——HTTP 头先于音频生成完成，token 计数不可能在流头里；usage=None
        由流式收尾按输入文本估算兜底（见 inference_handler._complete_stream_usage）。
        裸字节流没有终态事件可收尾：干净 EOF 后补一个空 wire 帧携带
        finish_reason=stop（不产生输出字节），流式收尾据此记正常完成而非
        interrupted；异常/断连路径走不到这一行，仍按中断计。
        ``meta`` 收上游 Content-Type（音频协商值不归一），由 forward 侧在首事件
        后补进 ForwardResult 供流式响应构造。
        """
        async with client.stream("POST", url, content=json_payload(body), headers=headers) as resp:
            if resp.is_error:
                await resp.aread()
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "application/octet-stream")
            _check_speech_content_type(content_type)
            meta["content-type"] = content_type
            chunks = resp.aiter_bytes()
            first = await anext(chunks, b"")
            if not first:
                raise InvalidSpeechResponse("empty upstream audio")
            # 只对疑似 JSON 或单独的 WAV 头做有限缓冲，PCM 首字节也可能是花括号。
            if _needs_speech_prefix(first):
                prefix = bytearray(first)
                while len(prefix) < _SPEECH_PREFIX_LIMIT and _needs_speech_prefix(prefix):
                    if _json_object(prefix) is not None:
                        raise InvalidSpeechResponse("upstream speech failed")
                    chunk = await anext(chunks, b"")
                    if not chunk:
                        break
                    prefix.extend(chunk)
                first = bytes(prefix)
                # 错误详情可能长于缓冲区。首个 JSON 字段已明确时不再等待全文。
                if len(first) >= _SPEECH_PREFIX_LIMIT and re.match(
                    rb'\s*\{\s*"[^"\x00-\x1f]+"\s*:', first[:_SPEECH_PREFIX_LIMIT]
                ):
                    raise InvalidSpeechResponse("upstream speech failed")
                validate_speech_response(content_type, first)
            yield StreamEvent(wire=first)
            async for chunk in chunks:
                yield StreamEvent(wire=chunk)
        yield StreamEvent(wire=b"", finish_reason="stop")


def get_transcriptions_client(api_base: str | None = None, api_key: str | None = None) -> httpx.AsyncClient:
    """共享转写连接池（httpx 按 origin 池化，与 openai 面同池）。"""
    return TranscriptionsAdapter.get_client(api_base, api_key)


def get_speech_client(api_base: str | None = None, api_key: str | None = None) -> httpx.AsyncClient:
    """共享 speech 连接池（httpx 按 origin 池化，与 openai 面同池）。"""
    return SpeechAdapter.get_client(api_base, api_key)
