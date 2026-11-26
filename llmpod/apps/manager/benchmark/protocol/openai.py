"""openai 协议（/v1/chat/completions）的请求构造与响应解析（执行器侧）。

消费侧只关心计时与用量，所以流式解析的产出是「归一化事件」而不是完整响应对象：

- ``TEXT_DELTA`` / ``REASONING_DELTA`` / ``TOOL_ARGS_DELTA``：有效内容增量。三者都算
  「首 Token」的来源——思考内容与工具参数同样是模型产出的 token，不能把「思考结束后
  的可见答案首字」误当成同一口径的首 Token。
- ``USAGE``：末尾 chunk 携带的 usage 对象（网关转发时已补 stream_options.include_usage）。
- ``FINISH``：某个 choice 的 finish_reason 变为非空。
- ``ERROR``：上游在 200 响应里以事件形式报错（部分兼容服务会这样做）。

响应头、role、空 delta、心跳、``[DONE]`` 都不算内容。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, AsyncIterator

CHAT_COMPLETIONS_PATH = "/v1/chat/completions"


class StreamEventKind(StrEnum):
    TEXT_DELTA = "text_delta"
    REASONING_DELTA = "reasoning_delta"
    TOOL_ARGS_DELTA = "tool_args_delta"
    USAGE = "usage"
    FINISH = "finish"
    ERROR = "error"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """流式响应里的一个归一化事件。"""

    kind: StreamEventKind
    text: str | None = None
    usage: dict | None = None
    finish_reason: str | None = None
    message: str | None = None

    @property
    def is_content(self) -> bool:
        """是否为有效内容增量（计入首 / 末内容时刻）。"""
        return self.kind in (
            StreamEventKind.TEXT_DELTA,
            StreamEventKind.REASONING_DELTA,
            StreamEventKind.TOOL_ARGS_DELTA,
        )


@dataclass(frozen=True, slots=True)
class ChatCompletionResult:
    """非流式 chat.completion 响应里驱动需要的部分。"""

    usage: dict | None
    finish_reason: str | None
    content: str
    reasoning: str
    tool_arguments: str

    @property
    def has_content(self) -> bool:
        return bool(self.content or self.reasoning or self.tool_arguments)


class ProtocolShapeError(Exception):
    """响应不是可识别的协议形状（JSON 解析失败、流在结束标记前中断等）。"""


def build_chat_payload(
    *,
    model: str,
    messages: list[dict],
    max_tokens: int,
    stream: bool,
) -> dict:
    """组装 chat.completions 请求体。

    流式显式带 ``stream_options.include_usage``：网关转发时也会补这一项，这里带上是
    为了让执行器构造的请求自洽——不依赖「对面一定会替我改请求体」。
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


def _deltas(chunk: dict) -> list[dict]:
    """chunk 里所有 choice 的 delta 对象（非对象的 choice 跳过）。"""
    out: list[dict] = []
    choices = chunk.get("choices")
    if not isinstance(choices, list):
        return out
    for choice in choices:
        if isinstance(choice, dict):
            delta = choice.get("delta")
            if isinstance(delta, dict):
                out.append(delta)
    return out


def _finish_reason(chunk: dict) -> str | None:
    """chunk 里第一个带值的 finish_reason。"""
    choices = chunk.get("choices")
    if not isinstance(choices, list):
        return None
    for choice in choices:
        if isinstance(choice, dict) and choice.get("finish_reason"):
            return str(choice["finish_reason"])
    return None


def _error_message(chunk: dict) -> str | None:
    """上游在流里以内嵌 error 对象报错时的说明文字。"""
    error = chunk.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        return json.dumps(error, ensure_ascii=False)[:300]
    return None


async def iter_chat_stream(lines: AsyncIterator[str]) -> AsyncIterator[StreamEvent]:
    """把 SSE 文本行解析成归一化事件。

    每个以 ``data:`` 开头的行是一个 JSON chunk；``data: [DONE]`` 结束。其余行（空行、
    注释、``event:`` 等）忽略。JSON 解析失败抛 :class:`ProtocolShapeError`——那是上游
    协议不合形状，不该被当成「没有内容的成功响应」。
    """
    async for raw in lines:
        line = raw.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            # 显式产出结束事件再返回：调用方靠「有没有看到它」区分「走到终点」与
            # 「行流枯竭」（上游半途断开时没有这一行，连接就直接关了）
            yield StreamEvent(StreamEventKind.DONE)
            return
        try:
            chunk = json.loads(data)
        except ValueError as e:
            raise ProtocolShapeError(f"流式 chunk 不是合法 JSON: {data[:200]}") from e
        if not isinstance(chunk, dict):
            raise ProtocolShapeError(f"流式 chunk 不是 JSON 对象: {data[:200]}")

        message = _error_message(chunk)
        if message is not None:
            yield StreamEvent(StreamEventKind.ERROR, message=message)
            continue

        usage = chunk.get("usage")
        if isinstance(usage, dict):
            yield StreamEvent(StreamEventKind.USAGE, usage=usage)

        for delta in _deltas(chunk):
            content = delta.get("content")
            if isinstance(content, str) and content:
                yield StreamEvent(StreamEventKind.TEXT_DELTA, text=content)
            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                yield StreamEvent(StreamEventKind.REASONING_DELTA, text=reasoning)
            # 旧式 function_call（非 tool_calls）的参数增量同样算内容
            legacy = delta.get("function_call")
            if isinstance(legacy, dict):
                arguments = legacy.get("arguments")
                if isinstance(arguments, str) and arguments:
                    yield StreamEvent(StreamEventKind.TOOL_ARGS_DELTA, text=arguments)
            for tool in delta.get("tool_calls") or []:
                if not isinstance(tool, dict):
                    continue
                function = tool.get("function")
                if not isinstance(function, dict):
                    continue
                arguments = function.get("arguments")
                if isinstance(arguments, str) and arguments:
                    yield StreamEvent(StreamEventKind.TOOL_ARGS_DELTA, text=arguments)

        finish_reason = _finish_reason(chunk)
        if finish_reason is not None:
            yield StreamEvent(StreamEventKind.FINISH, finish_reason=finish_reason)


def parse_chat_completion(payload: Any) -> ChatCompletionResult:
    """解析非流式 chat.completion 响应。

    形状不对（不是对象、没有 choices、带 error）抛 :class:`ProtocolShapeError`。
    """
    if not isinstance(payload, dict):
        raise ProtocolShapeError("响应不是 JSON 对象")
    message = _error_message(payload)
    if message is not None:
        raise ProtocolShapeError(f"响应带错误对象: {message}")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProtocolShapeError("响应没有 choices")
    first = choices[0]
    message_body = first.get("message")
    if not isinstance(message_body, dict):
        raise ProtocolShapeError("响应第一个 choice 没有 message")
    content = message_body.get("content")
    reasoning = message_body.get("reasoning_content") or message_body.get("reasoning")
    tool_arguments = ""
    for tool in message_body.get("tool_calls") or []:
        if isinstance(tool, dict):
            function = tool.get("function")
            if isinstance(function, dict) and isinstance(function.get("arguments"), str):
                tool_arguments += function["arguments"]
    legacy = message_body.get("function_call")
    if isinstance(legacy, dict) and isinstance(legacy.get("arguments"), str):
        tool_arguments += legacy["arguments"]
    finish_reason = first.get("finish_reason")
    usage = payload.get("usage")
    return ChatCompletionResult(
        usage=usage if isinstance(usage, dict) else None,
        finish_reason=str(finish_reason) if finish_reason else None,
        content=content if isinstance(content, str) else "",
        reasoning=reasoning if isinstance(reasoning, str) else "",
        tool_arguments=tool_arguments,
    )
