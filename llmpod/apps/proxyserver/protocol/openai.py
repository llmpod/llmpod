"""OpenAI 系协议适配器：openai.chat 与 openai.embeddings。

转发走 httpx 裸调用（宽松解析，容忍引擎兼容层的未知/缺失字段），官方 openai SDK
不实例化客户端、不承担网络层。响应全量透传，仅 model 回写别名——别名契约：客户端
看到的 model 必须是其请求过的别名，漏出 served_model 会断回填链路。官方 SDK 对未知
字段 extra="allow"，按 SDK 字段集白名单会静默吞掉上游新字段（思考模型的
reasoning_content、vLLM 扩展字段 token_ids/stop_reason 等），故不做任何剔除。
chat 额外处理流式 SSE；embeddings 非流式。
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Iterator

import httpx
from pydantic_core import from_json

from llmpod.apps.proxyserver.data_tunnel import TunnelChatClient
from llmpod.apps.proxyserver.protocol.base import (
    ForwardResult,
    ProtocolAdapter,
    StreamEvent,
    UploadPart,
    UpstreamResponseError,
    bearer_headers,
    eager_stream,
    is_error_payload,
    json_payload,
    parse_error_event,
    raise_for_payload_error,
)
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.core.engine_http import EngineBody, aiter_utf8, open_json, post_engine
from llmpod.apps.proxyserver.encoding import lenient_utf8, parse_wire_json


class OpenAIAdapterBase(ProtocolAdapter):
    """openai SDK 家族共用：透传 + model 回写别名（client/URL/bearer 头均用基类默认）。"""

    protocol = "openai"

    _auth_headers = staticmethod(bearer_headers)

    def _shape_top_level(self, dumped: Any, alias_name: str) -> Any:
        """透传，仅 model 回写别名；非对象响应（标量/数组）原样透传不重写、不崩溃。"""
        raise_for_payload_error(dumped)
        if not isinstance(dumped, dict):
            return dumped
        return {**dumped, "model": alias_name}


def _reasoning_text(message: dict) -> str | None:
    for key in ("reasoning_content", "reasoning", "think"):
        value = message.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _tool_arguments(message: dict) -> Iterator[str]:
    call = message.get("function_call")
    if isinstance(call, dict) and isinstance(call.get("arguments"), str):
        yield call["arguments"]
    tools = message.get("tool_calls")
    if isinstance(tools, list):
        for tool in tools:
            function = tool.get("function") if isinstance(tool, dict) else None
            if isinstance(function, dict) and isinstance(function.get("arguments"), str):
                yield function["arguments"]


def chat_output_parts(response: Any) -> Iterator[str]:
    """仅在非流式上游缺报用量时遍历所有候选，和流式一样计入思考与工具参数。"""
    choices = response.get("choices") if isinstance(response, dict) else None
    if not isinstance(choices, list):
        return
    for choice in choices:
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            yield content
        elif isinstance(content, list):
            for part in content:
                text = part.get("text") if isinstance(part, dict) else part
                if isinstance(text, str):
                    yield text
        if reasoning := _reasoning_text(message):
            yield reasoning
        yield from _tool_arguments(message)


def _chat_finish_reason(shaped: Any) -> str | None:
    """openai.chat 响应的结束原因（第一个带值的 choice）。

    收尾 chunk 才有值（``"length"`` = 撞到 max_tokens，``"stop"`` = 自然结束），
    中间帧是 null——调用方按「最后一个非空」收口。
    """
    if not isinstance(shaped, dict):
        return None
    finish_reason = None
    for choice in shaped.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        raise_for_payload_error(choice)
        reason = choice.get("finish_reason")
        if reason == "error":
            raise UpstreamResponseError("upstream chat generation failed")
        if not finish_reason and isinstance(reason, str):
            finish_reason = reason or None
    return finish_reason


async def _chat_data(resp: EngineBody | httpx.Response) -> AsyncIterator[tuple[str, bool, bool]]:
    """按收到的文本块切分非空行，只保留末尾未完成的一行。

    SSE 只认 CR 和 LF，不能用 splitlines 拆开 JSON 字符串里的 U+2028 等。
    Chat 每个 data 行独立成帧，CRLF 多出的空行可直接跳过。
    """
    partial: list[str] = []
    error_event = False
    if (
        isinstance(resp, httpx.Response)
        and not resp.is_stream_consumed
        and "content-encoding" not in resp.headers
        and resp.encoding == "utf-8"
    ):
        # Keep HTTPX's raw stream lifecycle and byte counters, but skip
        # re-chunking uncompressed SSE once as bytes and again as text.
        blocks = aiter_utf8(resp.aiter_raw())
    else:
        blocks = resp.aiter_text()
    async for block in blocks:
        lines = block.replace("\r", "\n").split("\n")
        tail = lines.pop()
        if lines and partial:
            partial.append(lines[0])
            lines[0] = "".join(partial)
            partial.clear()
        if tail:
            partial.append(tail)
        # 常见的单帧块 "data: ...\n\n" 无需创建帧列表。半行留给下次读取。
        if len(lines) == 2 and not lines[1] and lines[0].startswith("data: "):
            data = lines[0][6:].strip()
            yield data, False, error_event
            error_event = False
            if data == "[DONE]":
                return
            continue
        # 只标记已完整收到的下一帧。注释、空行和半行均不应延迟当前帧。
        frames = []
        for raw in lines:
            line = raw.strip()
            if line.startswith("event:"):
                error_event = line[6:].strip() == "error"
            elif line.startswith("data:"):
                frames.append((line[5:].strip(), error_event))
                error_event = False
        for i, (data, is_error) in enumerate(frames):
            yield data, i + 1 < len(frames) and frames[i + 1][0] != "[DONE]", is_error
            if data == "[DONE]":
                return
    if partial and (line := "".join(partial).strip()).startswith("data:"):
        yield line[5:].strip(), False, error_event


def _open_chat(client: httpx.AsyncClient | TunnelChatClient, url: str, body: dict, headers: dict, *, stream: bool):
    content = json_payload(body)
    if isinstance(client, TunnelChatClient):
        return client.open_json(url, content, headers, stream=stream)
    return open_json(client, url, content, headers, stream=stream)


class OpenAIChatAdapter(OpenAIAdapterBase):
    """openai.chat 适配：全量透传 + model 回写别名 + 流式 SSE。"""

    async def forward(
        self,
        client: httpx.AsyncClient | TunnelChatClient,
        target: RouteTarget,
        *,
        alias_name: str,
        payload: dict,
        passthrough_headers: dict[str, str] | None = None,
        files: list[UploadPart] | None = None,
    ) -> ForwardResult:
        body = dict(payload)
        body["model"] = target.served_model
        if body.get("stream"):
            body["stream_options"] = {"include_usage": True}  # 末 chunk 带 usage
        url = self._url(target, "/chat/completions")
        headers = self._auth_headers(target.api_key)

        if body.get("stream"):
            return await eager_stream(self._stream_chat(client, url, body, headers, alias_name))

        async with _open_chat(client, url, body, headers, stream=False) as resp:
            shaped = self._shape_top_level(parse_wire_json(await resp.aread()), alias_name)
        usage = shaped.get("usage") if isinstance(shaped, dict) else None
        return ForwardResult(body=shaped, usage=usage, finish_reason=_chat_finish_reason(shaped))

    async def _stream_chat(
        self, client: httpx.AsyncClient | TunnelChatClient, url: str, body: dict, headers: dict, alias_name: str
    ) -> AsyncIterator[StreamEvent]:
        """流式 SSE 逐 chunk 整形 → StreamEvent（model 回写别名），[DONE] 收尾。"""
        finished = False
        async with _open_chat(client, url, body, headers, stream=True) as resp:
            async for data, more_buffered, error_event in _chat_data(resp):
                if error_event:
                    wire = lenient_utf8(f"event: error\ndata: {data}\n\n")
                    yield StreamEvent.from_error(wire, parse_error_event(data))
                    return
                if data == "[DONE]":
                    finished = True
                    break
                try:
                    parsed = from_json(data, cache_strings="keys")
                except ValueError:
                    # 兼容转义的孤立代理项，并保留坏帧的 JSONDecodeError 分类。
                    parsed = json.loads(data)
                if not isinstance(parsed, dict):
                    # 畸形上游（data 非对象）：原样透传，不重写 model、不崩溃
                    yield StreamEvent(wire=lenient_utf8(f"data: {json.dumps(parsed, ensure_ascii=False)}\n\n"))
                    continue
                if is_error_payload(parsed):
                    if "model" in parsed:
                        parsed["model"] = alias_name
                    yield StreamEvent.from_error(b"data: " + json_payload(parsed) + b"\n\n", parsed)
                    return
                parsed["model"] = alias_name
                parts = []
                reasoning_parts = []
                extra_parts = []
                finish_reason = None
                for choice in parsed.get("choices") or ():
                    reason = choice.get("finish_reason")
                    if reason == "error" or choice.get("error"):
                        wire = b"data: " + json_payload(parsed) + b"\n\n"
                        yield StreamEvent.from_error(wire, choice, finish_reason="error")
                        return
                    delta = choice.get("delta") or {}
                    if not finish_reason and isinstance(reason, str):
                        finish_reason = reason or None
                    if content := delta.get("content"):
                        parts.append(content)
                        if len(delta) == 1:
                            continue
                    reasoning = _reasoning_text(delta)
                    if reasoning:
                        reasoning_parts.append(reasoning)
                        extra_parts.append(reasoning)
                    if delta.get("function_call") or delta.get("tool_calls"):
                        extra_parts.extend(_tool_arguments(delta))
                if finish_reason:
                    finished = True
                yield StreamEvent(
                    wire=b"data: " + json_payload(parsed) + b"\n\n",
                    usage=parsed.get("usage") if isinstance(parsed.get("usage"), dict) else None,
                    text="".join(parts) if parts else None,
                    reasoning="".join(reasoning_parts) if reasoning_parts else None,
                    billable_text="".join(extra_parts) if extra_parts else None,
                    finish_reason=finish_reason,
                    more_buffered=more_buffered,
                )
        # 部分兼容引擎只发带 finish_reason 的尾帧。两种终态都没有时不能补造成功。
        if finished:
            yield StreamEvent(wire=b"data: [DONE]\n\n")
        else:
            yield StreamEvent(wire=b"", upstream_error="upstream chat stream ended before completion")


class OpenAIEmbeddingsAdapter(OpenAIAdapterBase):
    """embeddings 适配：非流式，model 回写 + 透传；计费与落账照常（有真实 usage）。"""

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
        body = dict(payload)
        body["model"] = target.served_model
        url = self._url(target, "/embeddings")
        resp = await post_engine(client, url, content=json_payload(body), headers=self._auth_headers(target.api_key))
        shaped = self._shape_top_level(parse_wire_json(resp.content), alias_name)
        usage = shaped.get("usage") if isinstance(shaped, dict) else None
        return ForwardResult(body=shaped, usage=usage)


def get_openai_client(api_base: str | None = None, api_key: str | None = None) -> httpx.AsyncClient:
    """共享 openai 连接池（httpx 按 origin 池化）。"""
    return OpenAIAdapterBase.get_client(api_base, api_key)
