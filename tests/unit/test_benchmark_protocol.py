"""基准测试协议适配：SSE 流解析与 JSON 响应解析（逐形状）。"""

from __future__ import annotations

import json
from typing import AsyncIterator

import pytest

from llmpod.apps.manager.benchmark.protocol.openai import (
    ProtocolShapeError,
    StreamEvent,
    StreamEventKind,
    ToolCallAccumulator,
    build_chat_payload,
    iter_chat_stream,
    parse_chat_completion,
)

USAGE = {"prompt_tokens": 1000, "completion_tokens": 8, "total_tokens": 1008}
DONE = "data: [DONE]"


async def _lines(*rows: str) -> AsyncIterator[str]:
    for row in rows:
        yield row


def _chunk(delta: dict | None, finish_reason: str | None = None) -> str:
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish_reason}]})


def _sse(*data_rows: str) -> tuple[str, ...]:
    """把若干 data 行拼成 SSE 文本行序列（含空行分隔）。"""
    rows: list[str] = []
    for row in data_rows:
        rows.append(row)
        rows.append("")
    return tuple(rows)


async def _kinds(rows: tuple[str, ...]) -> list[StreamEventKind]:
    return [event.kind async for event in iter_chat_stream(_lines(*rows))]


async def _collect(rows: tuple[str, ...]) -> list[StreamEvent]:
    return [event async for event in iter_chat_stream(_lines(*rows))]


class TestPayload:
    def test_streaming_requests_usage(self):
        payload = build_chat_payload(
            model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=16, stream=True
        )
        assert payload["stream"] is True
        assert payload["stream_options"] == {"include_usage": True}
        assert payload["max_tokens"] == 16

    def test_non_streaming_has_no_stream_options(self):
        payload = build_chat_payload(model="m", messages=[], max_tokens=16, stream=False)
        assert payload["stream"] is False
        assert "stream_options" not in payload

    def test_agent_fields_are_absent_unless_given(self):
        """固定并发 / 阶梯的请求不带工具与思考参数。"""
        payload = build_chat_payload(model="m", messages=[], max_tokens=16, stream=True)
        for key in ("tools", "tool_choice", "reasoning_effort"):
            assert key not in payload

    def test_agent_fields_pass_through_unchanged(self):
        """工具与思考参数原样放进请求体，不做任何转换。"""
        tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]
        forced = {"type": "function", "function": {"name": "f"}}
        payload = build_chat_payload(
            model="m", messages=[], max_tokens=16, stream=True, tools=tools, tool_choice=forced, reasoning_effort="high"
        )
        assert payload["tools"] == tools
        assert payload["tool_choice"] == forced
        assert payload["reasoning_effort"] == "high"

    def test_tool_choice_none_is_sent_as_the_string(self):
        payload = build_chat_payload(
            model="m", messages=[], max_tokens=16, stream=True, tools=[{"x": 1}], tool_choice="none"
        )
        assert payload["tool_choice"] == "none"


class TestStreamShapes:
    async def test_normal_stream(self):
        events = await _collect(
            _sse(
                _chunk({"role": "assistant", "content": ""}),
                _chunk({"content": "你好"}),
                _chunk({"content": "，世界"}),
                _chunk(None, finish_reason="stop"),
                "data: " + json.dumps({"choices": [], "usage": USAGE}),
                DONE,
            )
        )
        # 首帧只有 role + 空 content：不算内容
        assert [e.kind for e in events] == [
            StreamEventKind.TEXT_DELTA,
            StreamEventKind.TEXT_DELTA,
            StreamEventKind.FINISH,
            StreamEventKind.USAGE,
            StreamEventKind.DONE,
        ]
        assert "".join(e.text for e in events if e.is_content) == "你好，世界"
        assert events[-2].usage == USAGE

    async def test_single_token(self):
        kinds = await _kinds(_sse(_chunk({"content": "x"}), _chunk(None, "stop"), DONE))
        assert kinds == [StreamEventKind.TEXT_DELTA, StreamEventKind.FINISH, StreamEventKind.DONE]

    async def test_empty_stream_is_not_content(self):
        """空流：只有 role 帧与结束帧，没有任何内容事件。"""
        events = await _collect(_sse(_chunk({"role": "assistant"}), _chunk(None, "stop"), DONE))
        assert [e.kind for e in events] == [StreamEventKind.FINISH, StreamEventKind.DONE]
        assert not any(e.is_content for e in events)

    async def test_truncated_stream_has_no_done_event(self):
        """上游半途断开：没有 [DONE] 这一行，行流直接枯竭——调用方据此判定截断。"""
        kinds = await _kinds(_sse(_chunk({"content": "还没说完就"})))
        assert kinds == [StreamEventKind.TEXT_DELTA]

    async def test_done_ends_iteration(self):
        """[DONE] 之后即使还有行也不再产出。"""
        kinds = await _kinds(_sse(_chunk({"content": "a"}), DONE, _chunk({"content": "b"})))
        assert kinds == [StreamEventKind.TEXT_DELTA, StreamEventKind.DONE]

    async def test_stream_without_usage(self):
        kinds = await _kinds(_sse(_chunk({"content": "hi"}), DONE))
        assert StreamEventKind.USAGE not in kinds

    async def test_reasoning_counts_as_content(self):
        """思考内容是模型产出的 token，算首 Token 的来源。"""
        events = await _collect(
            _sse(
                _chunk({"reasoning_content": "让我想想"}),
                _chunk({"reasoning_content": "……"}),
                _chunk({"content": "答案"}),
                _chunk(None, "stop"),
                DONE,
            )
        )
        kinds = [e.kind for e in events]
        assert kinds == [
            StreamEventKind.REASONING_DELTA,
            StreamEventKind.REASONING_DELTA,
            StreamEventKind.TEXT_DELTA,
            StreamEventKind.FINISH,
            StreamEventKind.DONE,
        ]
        assert all(e.is_content for e in events[:3])

    async def test_reasoning_field_alias(self):
        kinds = await _kinds(_sse(_chunk({"reasoning": "嗯"}), DONE))
        assert kinds == [StreamEventKind.REASONING_DELTA, StreamEventKind.DONE]

    async def test_tool_arguments_stream_counts_as_content(self):
        """工具调用分片：首片带 id/name、后续片只有 arguments 增量。

        首片产 TOOL_CALL_START（带调用身份，不算内容）；参数增量产 TOOL_ARGS_DELTA（算内容）。
        """
        first = {
            "tool_calls": [
                {"index": 0, "id": "call_1", "type": "function", "function": {"name": "search", "arguments": ""}}
            ]
        }
        second = {"tool_calls": [{"index": 0, "function": {"arguments": '{"q":'}}]}
        third = {"tool_calls": [{"index": 0, "function": {"arguments": '"x"}'}}]}
        events = await _collect(_sse(_chunk(first), _chunk(second), _chunk(third), _chunk(None, "tool_calls"), DONE))
        assert [e.kind for e in events] == [
            StreamEventKind.TOOL_CALL_START,
            StreamEventKind.TOOL_ARGS_DELTA,
            StreamEventKind.TOOL_ARGS_DELTA,
            StreamEventKind.FINISH,
            StreamEventKind.DONE,
        ]
        start = events[0]
        assert (start.tool_index, start.tool_call_id, start.tool_name) == (0, "call_1", "search")
        assert not start.is_content
        assert all(e.is_content for e in events[1:3])
        assert [e.tool_index for e in events[1:3]] == [0, 0]
        assert "".join(e.text for e in events if e.is_content) == '{"q":"x"}'
        assert events[-2].finish_reason == "tool_calls"

    async def test_parallel_tool_calls_are_kept_apart_by_index(self):
        """模型一次返回两个工具调用：分片按 index 归并，互不串。"""
        events = await _collect(
            _sse(
                _chunk({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "read", "arguments": ""}}]}),
                _chunk({"tool_calls": [{"index": 1, "id": "b", "function": {"name": "write", "arguments": ""}}]}),
                _chunk({"tool_calls": [{"index": 1, "function": {"arguments": '{"path"'}}]}),
                _chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"file"'}}]}),
                _chunk({"tool_calls": [{"index": 1, "function": {"arguments": ': "x"}'}}]}),
                _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ': "y"}'}}]}),
                _chunk(None, "tool_calls"),
                DONE,
            )
        )
        acc = ToolCallAccumulator()
        for e in events:
            if e.kind is StreamEventKind.TOOL_CALL_START:
                acc.feed(e.tool_index, call_id=e.tool_call_id, name=e.tool_name, arguments=None)
            elif e.kind is StreamEventKind.TOOL_ARGS_DELTA:
                acc.feed(e.tool_index, call_id=None, name=None, arguments=e.text)
        calls = acc.finish()
        assert [(c.id, c.name, c.arguments) for c in calls] == [
            ("a", "read", '{"file": "y"}'),
            ("b", "write", '{"path": "x"}'),
        ]

    async def test_tool_call_with_arguments_in_first_chunk(self):
        """有的实现首片就带参数：身份与内容都要产出。"""
        events = await _collect(
            _sse(_chunk({"tool_calls": [{"index": 0, "id": "c", "function": {"name": "f", "arguments": "{}"}}]}), DONE)
        )
        assert [e.kind for e in events] == [
            StreamEventKind.TOOL_CALL_START,
            StreamEventKind.TOOL_ARGS_DELTA,
            StreamEventKind.DONE,
        ]

    async def test_tool_call_without_index_defaults_to_zero(self):
        events = await _collect(
            _sse(_chunk({"tool_calls": [{"id": "c", "function": {"name": "f", "arguments": "1"}}]}), DONE)
        )
        assert [e.tool_index for e in events[:2]] == [0, 0]

    async def test_legacy_function_call_arguments(self):
        kinds = await _kinds(_sse(_chunk({"function_call": {"arguments": "{"}}), DONE))
        assert kinds == [StreamEventKind.TOOL_ARGS_DELTA, StreamEventKind.DONE]

    async def test_non_content_lines_are_ignored(self):
        rows = (": keep-alive", "event: message", "", "   ", _chunk({"content": "a"}), DONE)
        assert await _kinds(rows) == [StreamEventKind.TEXT_DELTA, StreamEventKind.DONE]

    async def test_data_without_space_prefix(self):
        kinds = await _kinds(("data:" + json.dumps({"choices": [{"delta": {"content": "ok"}}]}), DONE))
        assert kinds == [StreamEventKind.TEXT_DELTA, StreamEventKind.DONE]

    async def test_error_event_inside_stream(self):
        rows = _sse("data: " + json.dumps({"error": {"message": "engine exploded", "code": "boom"}}), DONE)
        events = await _collect(rows)
        assert events[0].kind == StreamEventKind.ERROR
        assert events[0].message == "engine exploded"

    async def test_empty_error_object_falls_back_to_raw_json(self):
        events = await _collect(_sse("data: " + json.dumps({"error": {"code": "boom"}})))
        assert events[0].kind == StreamEventKind.ERROR
        assert "boom" in events[0].message

    async def test_malformed_json_is_protocol_error(self):
        with pytest.raises(ProtocolShapeError, match="不是合法 JSON"):
            await _kinds(_sse("data: {not json"))

    async def test_non_object_chunk_is_protocol_error(self):
        with pytest.raises(ProtocolShapeError, match="不是 JSON 对象"):
            await _kinds(_sse("data: [1, 2, 3]"))

    async def test_empty_delta_and_zero_values_are_not_content(self):
        """content 为空串 / None / 0：都不是内容，且不崩。"""
        assert await _kinds(_sse(_chunk({"content": ""}), _chunk({"content": None}), _chunk({"reasoning": 0}))) == []

    async def test_usage_before_content_order_is_preserved(self):
        """usage 理论上在末尾；即便上游乱序也不影响——驱动按事件类型各取所需。"""
        rows = _sse("data: " + json.dumps({"choices": [], "usage": USAGE}), _chunk({"content": "a"}), DONE)
        assert await _kinds(rows) == [StreamEventKind.USAGE, StreamEventKind.TEXT_DELTA, StreamEventKind.DONE]


class TestCompletionShapes:
    def _body(self, message: dict, **extra) -> dict:
        return {"choices": [{"index": 0, "message": message, "finish_reason": "stop"}], **extra}

    def test_plain_completion(self):
        result = parse_chat_completion(self._body({"role": "assistant", "content": "hello"}, usage=USAGE))
        assert result.content == "hello"
        assert result.usage == USAGE
        assert result.finish_reason == "stop"
        assert result.has_content

    def test_completion_without_usage(self):
        result = parse_chat_completion(self._body({"role": "assistant", "content": "hi"}))
        assert result.usage is None

    def test_completion_with_reasoning_and_tools(self):
        message = {
            "role": "assistant",
            "content": None,
            "reasoning_content": "想想",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
        }
        result = parse_chat_completion(self._body(message))
        assert result.reasoning == "想想"
        assert result.tool_arguments == "{}"
        assert [(c.id, c.name, c.arguments) for c in result.tool_calls] == [("c1", "f", "{}")]
        assert result.content == ""
        assert result.has_content

    def test_completion_with_several_tool_calls_keeps_order(self):
        message = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "read", "arguments": '{"f": 1}'}},
                {"id": "b", "type": "function", "function": {"name": "write", "arguments": '{"f": 2}'}},
            ],
        }
        result = parse_chat_completion(self._body(message))
        assert [c.name for c in result.tool_calls] == ["read", "write"]
        assert result.tool_arguments == '{"f": 1}{"f": 2}'

    def test_empty_message_has_no_content(self):
        result = parse_chat_completion(self._body({"role": "assistant", "content": ""}))
        assert not result.has_content

    @pytest.mark.parametrize(
        "payload",
        [
            "not a dict",
            {"error": {"message": "bad request"}},
            {"choices": []},
            {"choices": "oops"},
            {"choices": [{"message": "not a dict"}]},
            {},
        ],
    )
    def test_bad_shapes_are_protocol_errors(self, payload):
        with pytest.raises(ProtocolShapeError):
            parse_chat_completion(payload)

    def test_finish_reason_length_is_preserved(self):
        """撞到 max_tokens 时 finish_reason 是 length——照取，不猜。"""
        body = {"choices": [{"message": {"role": "assistant", "content": "截断"}, "finish_reason": "length"}]}
        assert parse_chat_completion(body).finish_reason == "length"
