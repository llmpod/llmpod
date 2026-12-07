"""openai 协议（/v1/chat/completions）的请求构造与响应解析（执行器侧）。

消费侧只关心计时与用量，所以流式解析的产出是「归一化事件」而不是完整响应对象：

- ``TEXT_DELTA`` / ``REASONING_DELTA`` / ``TOOL_ARGS_DELTA``：有效内容增量。三者都算
  「首 Token」的来源——思考内容与工具参数同样是模型产出的 token，不能把「思考结束后
  的可见答案首字」误当成同一口径的首 Token。
- ``USAGE``：末尾 chunk 携带的 usage 对象（网关转发时已补 stream_options.include_usage）。
- ``FINISH``：某个 choice 的 finish_reason 变为非空。
- ``ERROR``：上游在 200 响应里以事件形式报错（部分兼容服务会这样做）。
- ``TOOL_CALL_START``：一次工具调用的首片（带 id 与 name），不算内容；会话执行器靠它
  拿到调用身份，再用 :class:`ToolCallAccumulator` 把分片聚合成完整的调用。

响应头、role、空 delta、心跳、``[DONE]`` 都不算内容。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, AsyncIterator

from llmpod.apps.manager.benchmark.contract import ToolCall

CHAT_COMPLETIONS_PATH = "/v1/chat/completions"

__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "ToolCall",
    "StreamEventKind",
    "StreamEvent",
    "ToolCallAccumulator",
    "ChatCompletionResult",
    "ProtocolShapeError",
    "build_chat_payload",
    "iter_chat_stream",
    "parse_chat_completion",
]


class StreamEventKind(StrEnum):
    TEXT_DELTA = "text_delta"
    REASONING_DELTA = "reasoning_delta"
    TOOL_ARGS_DELTA = "tool_args_delta"
    USAGE = "usage"
    FINISH = "finish"
    ERROR = "error"
    DONE = "done"
    # 一次工具调用的首片（带 id / name）。arguments 为空的首片不算内容，但会话执行器
    # 需要它拿到调用的身份，所以单独成一种事件
    TOOL_CALL_START = "tool_call_start"


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """流式响应里的一个归一化事件。"""

    kind: StreamEventKind
    text: str | None = None
    usage: dict | None = None
    finish_reason: str | None = None
    message: str | None = None
    # 仅 TOOL_ARGS_DELTA：本次增量所属工具调片的分片序号（delta.tool_calls[].index），
    # 同一次调用的多个分片序号相同；聚合按它归并
    tool_index: int | None = None
    # 仅 TOOL_CALL_START：新一次工具调用的身份（首片带 id 与 name）
    tool_call_id: str | None = None
    tool_name: str | None = None

    @property
    def is_content(self) -> bool:
        """是否为有效内容增量（计入首 / 末内容时刻）。"""
        return self.kind in (
            StreamEventKind.TEXT_DELTA,
            StreamEventKind.REASONING_DELTA,
            StreamEventKind.TOOL_ARGS_DELTA,
        )


class ToolCallAccumulator:
    """把流式的工具调用分片按 ``index`` 聚合成完整调用。

    openai 流式里一次工具调用拆成多个分片：首片带 ``index / id / function.name``，
    ``arguments`` 为空串；后续片同一个 ``index``、只有 ``function.arguments`` 的增量。
    多个工具调用并行时 ``index`` 不同。按 index 归并、arguments 顺序拼接。
    """

    def __init__(self) -> None:
        self._order: list[int] = []  # index 首次出现的顺序，保证输出顺序稳定
        self._ids: dict[int, str] = {}
        self._names: dict[int, str] = {}
        self._arguments: dict[int, list[str]] = {}

    def feed(self, index: int, *, call_id: str | None, name: str | None, arguments: str | None) -> None:
        if index not in self._ids:
            self._order.append(index)
            self._ids[index] = ""
            self._names[index] = ""
            self._arguments[index] = []
        if call_id:
            self._ids[index] = call_id
        if name:
            self._names[index] = name
        if arguments:
            self._arguments[index].append(arguments)

    def finish(self) -> list[ToolCall]:
        return [
            ToolCall(id=self._ids[i], name=self._names[i], arguments="".join(self._arguments[i])) for i in self._order
        ]


@dataclass(frozen=True, slots=True)
class ChatCompletionResult:
    """非流式 chat.completion 响应里驱动需要的部分。"""

    usage: dict | None
    finish_reason: str | None
    content: str
    reasoning: str
    tool_calls: list[ToolCall]

    @property
    def tool_arguments(self) -> str:
        """全部工具调用的参数文本拼在一起（估算输出 token 用）。"""
        return "".join(call.arguments for call in self.tool_calls)

    @property
    def has_content(self) -> bool:
        return bool(self.content or self.reasoning or self.tool_calls)


class ProtocolShapeError(Exception):
    """响应不是可识别的协议形状（JSON 解析失败、流在结束标记前中断等）。"""


def build_chat_payload(
    *,
    model: str,
    messages: list[dict],
    max_tokens: int,
    stream: bool,
    tools: list[dict] | None = None,
    tool_choice: dict | str | None = None,
    reasoning_effort: str | None = None,
) -> dict:
    """组装 openai.chat 请求体（POST /v1/chat/completions）。

    流式显式带 ``stream_options.include_usage``：网关转发时也会补这一项，这里带上是
    为了让执行器构造的请求自洽——不依赖「对面一定会替我改请求体」。

    ``tools`` / ``tool_choice`` / ``reasoning_effort`` 只有 Coding Agent 会话会用到。
    ``tool_choice`` 既可以是 ``{"type": "function", "function": {"name": ...}}``（强制
    指定工具），也可以是字符串 ``"none"``（禁止工具）；原样放进请求体，不做转换——
    模型支不支持由真实响应说话（设计上不做能力预检）。
    """
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = tools
    if tool_choice is not None:
        payload["tool_choice"] = tool_choice
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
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
            # 旧式 function_call（非 tool_calls）的参数增量同样算内容，归到序号 0
            legacy = delta.get("function_call")
            if isinstance(legacy, dict):
                arguments = legacy.get("arguments")
                if isinstance(arguments, str) and arguments:
                    yield StreamEvent(StreamEventKind.TOOL_ARGS_DELTA, text=arguments, tool_index=0)
            for tool in delta.get("tool_calls") or []:
                if not isinstance(tool, dict):
                    continue
                function = tool.get("function")
                if not isinstance(function, dict):
                    continue
                index = tool.get("index")
                index = index if isinstance(index, int) else 0
                # 首片带 id 与 name（arguments 为空）：不是内容，但会话执行器要靠它拿到调用身份
                call_id = tool.get("id")
                call_id = call_id if isinstance(call_id, str) and call_id else None
                tool_name = function.get("name")
                tool_name = tool_name if isinstance(tool_name, str) and tool_name else None
                if call_id or tool_name:
                    yield StreamEvent(
                        StreamEventKind.TOOL_CALL_START,
                        tool_index=index,
                        tool_call_id=call_id,
                        tool_name=tool_name,
                    )
                arguments = function.get("arguments")
                if isinstance(arguments, str) and arguments:
                    yield StreamEvent(StreamEventKind.TOOL_ARGS_DELTA, text=arguments, tool_index=index)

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
    tool_calls: list[ToolCall] = []
    for tool in message_body.get("tool_calls") or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        tool_calls.append(
            ToolCall(
                id=str(tool.get("id") or ""),
                name=str(function.get("name") or ""),
                arguments=function.get("arguments") if isinstance(function.get("arguments"), str) else "",
            )
        )
    finish_reason = first.get("finish_reason")
    usage = payload.get("usage")
    return ChatCompletionResult(
        usage=usage if isinstance(usage, dict) else None,
        finish_reason=str(finish_reason) if finish_reason else None,
        content=content if isinstance(content, str) else "",
        reasoning=reasoning if isinstance(reasoning, str) else "",
        tool_calls=tool_calls,
    )
