"""协议层 openai.chat 转发与响应整形。

假引擎经 httpx.MockTransport 注入（与 SDK 契约测试同模式）。锁定：
- 请求侧：model 换 served_model、未知参数 extra_body 透传；
- 响应侧：model 回写别名（别名契约：客户端看到的 model 必须是其请求过的别名），其余
  全量透传（业界网关通行做法：白名单整形会静默吞掉上游新字段如
  reasoning_content，vLLM 扩展字段 token_ids/stop_reason 等原样转发）；
- 流式：逐 chunk model 回写、usage 在末 chunk；
- 错误：上游 HTTP/连接/解析异常向上抛（路由层归一化）。
"""

from __future__ import annotations

import base64
from contextlib import asynccontextmanager
import io
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import zipfile
from dataclasses import replace

import httpx
import pytest

from llmpod.apps.proxyserver.protocol import OpenAIChatAdapter
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.config.operations import OPENAI_CHAT


def _target(
    api_base="http://engine.test", served_model="internal-qwen3", api_key=None, path="/v1/chat/completions"
) -> RouteTarget:
    return RouteTarget(
        endpoint_id=1,
        deployment_id="dep-1",
        api_base=api_base,
        path=path,
        served_model=served_model,
        engine_type="vllm",
        weight=1,
        priority=0,
        protocol="openai",
        api_key=api_key,
    )


def _openai_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)


def _sse_lines(*chunks: dict) -> bytes:
    body = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"
    return body


class TestNonStreamForward:
    async def test_model_rewrite_and_unknown_fields_passthrough(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "created": 123,
                    "model": "internal-qwen3",
                    "vllm_private": {"latency": 0.5},  # 顶层未知字段 → 透传
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )

        client = _openai_client(handler)
        result = await OpenAIChatAdapter().forward(
            client,
            _target(),
            alias_name="qwen3-8b",
            payload={"model": "qwen3-8b", "messages": [{"role": "user", "content": "hi"}]},
        )

        # 请求侧：model 换成引擎内部名
        assert seen["body"]["model"] == "internal-qwen3"
        assert seen["path"] == "/v1/chat/completions"
        # 响应侧：model 回写别名，其余透传
        assert result.body["model"] == "qwen3-8b"
        assert result.body["vllm_private"] == {"latency": 0.5}
        assert result.body["usage"]["total_tokens"] == 5
        assert result.body["choices"][0]["message"]["content"] == "hi"

    async def test_extra_body_passthrough(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "id": "x",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )

        result = await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="a",
            payload={"model": "a", "messages": [], "future_engine_param": 42},
        )
        assert seen["body"]["future_engine_param"] == 42
        assert result.body["model"] == "a"

    async def test_non_object_response_passthrough_not_crash(self):
        """200 但顶层非对象（数组/标量）→ 原样透传、不崩、usage=None。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[1, 2, 3])

        result = await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="qwen3-8b",
            payload={"model": "qwen3-8b", "messages": []},
        )
        assert result.body == [1, 2, 3]  # 原样透传，不重写 model
        assert result.usage is None

    async def test_api_key_set_as_bearer_header(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(
                200,
                json={
                    "id": "x",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )

        await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(api_key="sk-ext"),
            alias_name="a",
            payload={"model": "a", "messages": []},
        )
        assert seen["auth"] == "Bearer sk-ext"

    async def test_no_auth_header_when_key_missing(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(
                200,
                json={
                    "id": "x",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )

        await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="a",
            payload={"model": "a", "messages": []},
        )
        assert seen["auth"] is None


@asynccontextmanager
async def _chat_writes(monkeypatch, *blocks):
    """消费真实 Chat 适配器和响应生成器，记录上游读取边界及最终计量。"""
    from llmpod.apps.proxyserver import inference_handler as handler

    reads, records = [], []

    class Fragments(httpx.AsyncByteStream):
        async def __aiter__(self):
            for block in blocks:
                reads.append(block)
                yield block

    monkeypatch.setattr(handler, "proxy_metrics", Mock())
    monkeypatch.setattr(handler, "settle_usage", AsyncMock())
    monkeypatch.setattr(handler, "build_record", lambda *a, **kw: kw)
    monkeypatch.setattr(handler, "spawn_log", lambda runtime, record: records.append(record))
    target = _target()
    entry = SimpleNamespace(name="public", targets=(target,))
    adapter = OpenAIChatAdapter()
    body = {"model": entry.name, "messages": [], "stream": True}
    async with _openai_client(lambda request: httpx.Response(200, stream=Fragments())) as client:
        result = await adapter.forward(client, target, alias_name=entry.name, payload=body)
        response = await handler.respond(
            Mock(),
            None,
            None,
            entry,
            None,
            None,
            target,
            adapter,
            result,
            body,
            OPENAI_CHAT,
            "chat-test",
            time.monotonic(),
            retry_count=0,
            route_reason="weighted",
        )
        try:
            yield response.body_iterator, reads, records
        finally:
            await response.body_iterator.aclose()
    handler.settle_usage.assert_awaited_once()
    assert len(records) == 1
    assert handler.settle_usage.await_args.args[3] == records[0]["usage"]


def _delta(text):
    return {"choices": [{"delta": {"content": text}}]}


class TestChatWrites:
    async def test_each_separate_delta_is_written_before_reading_the_next_block(self, monkeypatch):
        blocks = [_sse_lines(_delta(text)).removesuffix(b"data: [DONE]\n\n") for text in "abcd"]
        async with _chat_writes(monkeypatch, *blocks, b"data: [DONE]\n\n") as (writes, reads, records):
            for index, text in enumerate("abcd", 1):
                chunk = await anext(writes)
                assert len(reads) == index
                assert json.loads(chunk[6:])["choices"][0]["delta"]["content"] == text
            assert [chunk async for chunk in writes] == [b"data: [DONE]\n\n"]
        assert records[0]["response_payload"]["content"] == "abcd"
        assert "reasoning" not in records[0]["response_payload"]

    async def test_first_token_immediate_and_only_complete_buffered_frames_combined(self, monkeypatch):
        usage = {"prompt_tokens": 2, "completion_tokens": 4, "total_tokens": 6}
        tail = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage}
        first = _sse_lines(_delta("a"), _delta("b"), _delta("c")).split(b"data: [DONE]")[0]
        last = _sse_lines(_delta("d"), tail)
        async with _chat_writes(monkeypatch, first + b": ping\r\n\r\nda", last[2:]) as (writes, reads, records):
            one, two = await anext(writes), await anext(writes)
            assert one.count(b"data: ") == 1 and b'"a"' in one
            assert two.count(b"data: ") == 2 and two.index(b'"b"') < two.index(b'"c"')
            assert len(reads) == 1
            rest = [block async for block in writes]
            assert len(rest) == 2 and rest[-1] == b"data: [DONE]\n\n"
            frames = (one + two + rest[0]).split(b"\n\n")
            assert [json.loads(f[6:])["model"] for f in frames if f] == ["public"] * 5
        assert records[0]["response_payload"]["content"] == "abcd"
        assert records[0]["finish_reason"] == "stop" and records[0]["usage"] == usage

    async def test_bad_frame_keeps_valid_prefix(self, monkeypatch):
        data = _sse_lines(_delta("a"), _delta("b")).replace(b"[DONE]", b"{broken")
        async with _chat_writes(monkeypatch, data) as (writes, _, records):
            assert b'"a"' in await anext(writes)
            assert b'"b"' in await anext(writes)
            with pytest.raises(json.JSONDecodeError):
                await anext(writes)
        assert records[0]["status"] == "error"
        assert records[0]["response_payload"]["content"] == "ab"

    async def test_write_limit_does_not_split_large_frames(self, monkeypatch):
        texts = ["first", "a" * 10000, "b" * 10000, "c" * 20000]
        async with _chat_writes(monkeypatch, _sse_lines(*map(_delta, texts))) as (writes, _, records):
            chunks = [chunk async for chunk in writes]
        assert [json.loads(c[6:])["choices"][0]["delta"]["content"] for c in chunks[:-1]] == texts
        assert records[0]["response_payload"]["content"] == "".join(texts)

    @pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
    async def test_reasoning_snapshot_excludes_tool_arguments(self, monkeypatch, field):
        first = {"choices": [{"delta": {field: "先"}}]}
        delta = {field: "想", "content": "答", "tool_calls": [{"function": {"arguments": "{}"}}]}
        data = _sse_lines(first, {"choices": [{"delta": delta}]}, _delta("案"))
        async with _chat_writes(monkeypatch, data) as (writes, _, records):
            wire = b"".join([chunk async for chunk in writes])
        assert json.loads(wire.splitlines()[2][6:])["choices"][0]["delta"] == delta
        assert records[0]["response_payload"] == {
            "model": "public",
            "role": "assistant",
            "content": "答案",
            "reasoning": "先想",
        }

    async def test_disconnect_after_reasoning_skips_unconsumed_content(self, monkeypatch):
        reasoning = {"choices": [{"delta": {"reasoning_content": "thinking"}}]}
        data = _sse_lines(reasoning, _delta("unread"), _delta("tail"))
        async with _chat_writes(monkeypatch, data) as (writes, _, records):
            first = await anext(writes)
            assert b"thinking" in first and b"unread" not in first
        assert records[0]["status"] == "interrupted"
        assert records[0]["response_payload"]["content"] == ""
        assert records[0]["response_payload"]["reasoning"] == "thinking"
        assert records[0]["usage"]["completion_tokens"] > 0


class TestStreamForward:
    async def test_single_frame_with_partial_next_line_keeps_all_choices_and_usage(self):
        """纯文本 choice 仍可带终止原因，后续 choice 的工具参数也需计量。"""
        chunk = {
            "model": "private",
            "choices": [
                {"delta": {"content": "答"}, "finish_reason": "stop"},
                {"delta": {"content": "案", "tool_calls": [{"function": {"arguments": "{}"}}]}},
            ],
            "usage": {"total_tokens": 3},
        }

        class Fragments(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: " + json.dumps(chunk).encode() + b"\n\nda"
                yield b"ta: [DONE]\n\n"
                raise AssertionError("received [DONE] but read another block")

        async with _openai_client(lambda request: httpx.Response(200, stream=Fragments())) as client:
            result = await OpenAIChatAdapter().forward(client, _target(), alias_name="public", payload={"stream": True})
            first, last = [event async for event in result.stream]
        assert not first.more_buffered
        assert first.text == "答案"
        assert first.billable_text == "{}"
        assert first.finish_reason == "stop"
        assert first.usage == chunk["usage"]
        assert json.loads(first.wire[6:]) == {**chunk, "model": "public"}
        assert last.wire == b"data: [DONE]\n\n"

    async def test_fragmented_chat_frames_preserve_unicode_and_per_event_metadata(self):
        """同一网络块内的多帧仍单独交付，JSON 文本中的 Unicode 换行符不是 SSE 边界。"""
        content = "答\u2028复\u2029完"
        choices = [
            {"delta": {"content": content, "reasoning": "think"}, "finish_reason": "stop"},
            {
                "delta": {
                    "content": "!",
                    "function_call": {"arguments": "first"},
                    "tool_calls": [{"function": {"arguments": "second"}}],
                },
                "finish_reason": "length",
            },
        ]
        payload = json.dumps({"choices": choices, "model": "private"}, ensure_ascii=False).encode()

        class Fragments(httpx.AsyncByteStream):
            async def __aiter__(self):
                cut = payload.index("答".encode()) + 1
                yield b": heartbeat\r\nda"
                yield b"ta: " + payload[:cut]
                yield payload[cut:] + b'\r\n\r\ndata: {"usage":{"total_tokens":17}}\n\ndata: [DONE]\r'
                raise AssertionError("收到 [DONE] 后不应再向上游读数据")

        async with _openai_client(lambda request: httpx.Response(200, stream=Fragments())) as client:
            result = await OpenAIChatAdapter().forward(client, _target(), alias_name="public", payload={"stream": True})
            first, second, last = [event async for event in result.stream]
        assert first.text == content + "!"
        assert first.billable_text == "thinkfirstsecond"
        assert first.finish_reason == "stop"
        assert json.loads(first.wire[6:]) == {"model": "public", "choices": choices}
        assert second.usage == {"total_tokens": 17}
        assert last.wire == b"data: [DONE]\n\n"

    async def test_bad_unterminated_frame_preserves_previous_delta_and_error_type(self):
        body = b'data: {"choices":[{"delta":{"content":"\\ud800"}}]}\n\ndata: {'
        async with _openai_client(lambda request: httpx.Response(200, content=body)) as client:
            result = await OpenAIChatAdapter().forward(client, _target(), alias_name="public", payload={"stream": True})
            first = await anext(result.stream)
            assert first.text == "\ud800"
            assert b"\xed\xa0\x80" in first.wire
            with pytest.raises(json.JSONDecodeError):
                await anext(result.stream)

    async def test_chunks_rewritten_streamed_and_final_usage(self):
        def handler(request: httpx.Request) -> httpx.Response:
            body = _sse_lines(
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                },
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "delta": {"content": "he"}, "finish_reason": None}],
                    "engine_extra": 1,
                },
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                },
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

        chunks = []
        result = await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="qwen3-8b",
            payload={"model": "qwen3-8b", "messages": [], "stream": True},
        )
        async for ev in result.stream:
            chunks.append(ev.wire)

        payloads = [json.loads(c.removeprefix(b"data: ").rstrip()) for c in chunks[:-1]]
        assert chunks[-1] == b"data: [DONE]\n\n"
        assert all(p["model"] == "qwen3-8b" for p in payloads)  # 逐 chunk 回写
        assert payloads[1]["engine_extra"] == 1  # chunk 顶层未知字段透传
        assert payloads[-1]["usage"]["total_tokens"] == 5  # 末 chunk usage

    async def test_reasoning_content_delta_passthrough(self):
        """思考模型帧 delta.reasoning_content 必须透传（白名单时代静默丢失的回归锁）。"""

        def handler(request: httpx.Request) -> httpx.Response:
            body = _sse_lines(
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "reasoning_content": "思考中"},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "delta": {"reasoning": "more thinking"}, "finish_reason": None}],
                },
                {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "delta": {"content": "答"}, "finish_reason": None}],
                },
            )
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

        result = await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="qwen3-8b",
            payload={"model": "qwen3-8b", "messages": [], "stream": True},
        )
        events = [ev async for ev in result.stream]
        chunks = [ev.wire for ev in events]
        assert events[0].billable_text == "思考中"
        assert events[1].billable_text == "more thinking"

        first = json.loads(chunks[0].removeprefix(b"data: ").rstrip())
        delta = first["choices"][0]["delta"]
        assert delta["role"] == "assistant"
        assert delta["reasoning_content"] == "思考中"
        third = json.loads(chunks[2].removeprefix(b"data: ").rstrip())
        assert third["choices"][0]["delta"]["content"] == "答"

    async def test_stream_non_object_chunk_passthrough(self):
        """流式 data 非对象（标量）→ 原样透传、不崩，后续 [DONE] 正常收尾。"""
        body = b"data: 42\n\n" + b"data: [DONE]\n\n"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

        result = await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="a",
            payload={"model": "a", "messages": [], "stream": True},
        )
        chunks = [ev.wire async for ev in result.stream]
        assert chunks[0] == b"data: 42\n\n"  # 标量原样透传
        assert chunks[-1] == b"data: [DONE]\n\n"

    async def test_stream_options_include_usage_injected(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                content=_sse_lines(
                    {
                        "id": "c",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "internal-qwen3",
                        "choices": [{"index": 0, "delta": {"content": "x"}, "finish_reason": "stop"}],
                    },
                    {
                        "id": "c",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "internal-qwen3",
                        "choices": [],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    },
                ),
                headers={"content-type": "text/event-stream"},
            )

        result = await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(),
            alias_name="a",
            payload={"model": "a", "messages": [], "stream": True},
        )
        async for _ in result.stream:
            pass

        assert seen["body"]["stream_options"] == {"include_usage": True}

    async def test_stream_connection_error_raises_in_forward(self):
        """流式上游 5xx 在 forward 内同步抛（eager 首事件），failover 循环可捕获。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": {"message": "overloaded"}})

        with pytest.raises(httpx.HTTPStatusError):
            await OpenAIChatAdapter().forward(
                _openai_client(handler),
                _target(),
                alias_name="a",
                payload={"model": "a", "messages": [], "stream": True},
            )


class TestErrorMapping:
    async def test_engine_429_raises_http_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "slow down"}})

        with pytest.raises(httpx.HTTPStatusError):
            await OpenAIChatAdapter().forward(
                _openai_client(handler),
                _target(),
                alias_name="a",
                payload={"model": "a", "messages": []},
            )


class TestUrlConstruction:
    """真机发现（2026-08-24）：ModelEndpoint.api_base 不带 /v1（编排侧写 host:port），
    openai 转发需把 base_url 归一化到版本根再拼 /chat/completions，否则引擎 404。"""

    async def _forward_url(self, api_base: str) -> str:
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return httpx.Response(
                200,
                json={
                    "id": "x",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "internal-qwen3",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )

        await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(api_base=api_base, path=None),
            alias_name="a",
            payload={"model": "a", "messages": []},
        )
        return seen["url"]

    async def test_appends_v1_when_path_empty(self):
        assert await self._forward_url("http://engine.test:8000") == "http://engine.test:8000/v1/chat/completions"

    async def test_keeps_existing_v1(self):
        assert await self._forward_url("http://engine.test:8000/v1") == "http://engine.test:8000/v1/chat/completions"

    async def test_keeps_custom_path(self):
        assert await self._forward_url("http://gw.test/api") == "http://gw.test/api/chat/completions"

    async def test_api_base_path_kept_and_joined(self):
        """api_base 自带版本根保留，path 作为子路径追加；边界斜杠统一补齐单个 /。"""
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return httpx.Response(200, json={})

        await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(api_base="https://gw.test/v2", path="/test/chat/completion"),
            alias_name="a",
            payload={"model": "a", "messages": []},
        )
        assert seen["url"] == "https://gw.test/v2/test/chat/completion"

    async def test_path_without_leading_slash(self):
        """path 缺前导斜杠时补齐，不产生畸形 host+path 拼接。"""
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return httpx.Response(200, json={})

        await OpenAIChatAdapter().forward(
            _openai_client(handler),
            _target(api_base="http://engine.test", path="v1/chat/completions"),
            alias_name="a",
            payload={"model": "a", "messages": []},
        )
        assert seen["url"] == "http://engine.test/v1/chat/completions"


class TestResponsePassthrough:
    """响应侧全量透传：vLLM 扩展字段（token_ids/stop_reason/routed_experts）、
    reasoning_content、message/delta/usage 未知字段一律原样转发，不做任何剔除——
    业界网关通行做法，仅 model 回写别名。"""

    def _client(self, handler):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)

    async def test_nonstream_choices_vllm_extensions_passthrough(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "id": "c",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "internal",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "hi",
                                "reasoning_content": "思考",
                                "secret_meta": 1,
                            },
                            "token_ids": [1, 2],
                            "stop_reason": "EOS",
                            "routed_experts": {"a": 1},
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2, "engine_usage": 9},
                },
            )

        result = await OpenAIChatAdapter().forward(
            self._client(handler),
            _target(),
            alias_name="a",
            payload={"model": "a", "messages": []},
        )
        choice = result.body["choices"][0]
        # 全量透传：vLLM 扩展字段、message/delta 未知字段、usage 扩展字段原样保留
        assert choice["token_ids"] == [1, 2]
        assert choice["stop_reason"] == "EOS"
        assert choice["routed_experts"] == {"a": 1}
        message = choice["message"]
        assert message["reasoning_content"] == "思考"
        assert message["secret_meta"] == 1
        assert result.body["usage"]["engine_usage"] == 9

    async def test_stream_chunk_vllm_extensions_passthrough(self):
        def handler(request: httpx.Request) -> httpx.Response:
            chunk = {
                "id": "c",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "internal",
                "choices": [
                    {"index": 0, "delta": {"content": "x", "hidden": 1}, "finish_reason": None, "token_ids": [5]}
                ],
            }
            return httpx.Response(
                200,
                content=b"data: " + json.dumps(chunk).encode() + b"\n\n" + b"data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        result = await OpenAIChatAdapter().forward(
            self._client(handler),
            _target(),
            alias_name="a",
            payload={"model": "a", "messages": [], "stream": True},
        )
        chunks = [ev.wire async for ev in result.stream]
        payload = json.loads(chunks[0][len(b"data: ") :].rstrip(b"\n"))
        choice = payload["choices"][0]
        assert choice["token_ids"] == [5]  # vLLM 扩展字段透传
        assert choice["delta"]["hidden"] == 1  # delta 未知字段透传


class TestSharedClientLimits:
    """共享客户端按配置划分子池，所有引擎共用进程级连接预算。"""

    async def test_limits_follow_settings(self, monkeypatch):
        from llmpod.apps.proxyserver.protocol import base
        from llmpod.config.settings import settings

        # 取一个不等于默认值的数：与默认值相同时分不清「读到了配置」还是「用了默认值」
        monkeypatch.setattr(settings, "upstream_max_connections", 7777)
        monkeypatch.setattr(base, "_shared_client", None)
        try:
            client = base.get_shared_client()
            assert base.get_shared_client() is client
            assert len(client.capacities) > 1
            assert sum(client.capacities) == 7777
            assert client._transport._pool._max_connections == client.capacities[0]
            assert client._transport._pool._max_keepalive_connections == client.capacities[0]
        finally:
            await base.close_shared_clients()
        assert client.is_closed

    async def test_default_is_above_httpx_builtin(self, monkeypatch):
        """默认值必须明显高于 httpx 内置的 100，否则等于没设。

        httpx.Limits() 自身的 max_connections 是 None（不限），100 是客户端内部给池用的
        默认值，要从真实客户端的池上读。
        """
        from llmpod.apps.proxyserver.protocol import base
        from llmpod.config.settings import Settings

        async with httpx.AsyncClient() as builtin:
            builtin_limit = builtin._transport._pool._max_connections
        assert builtin_limit == 100

        monkeypatch.setattr(base, "_shared_client", None)
        try:
            configured = sum(base.get_shared_client().capacities)
        finally:
            await base.close_shared_clients()
        assert configured == Settings().upstream_max_connections
        assert configured > builtin_limit


class TestImagesAdapter:
    """images 适配器：JSON 响应字节透传（无可回写 model）与带 model 的回写路径。"""

    _PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="

    def _adapter(self):
        from llmpod.apps.proxyserver.protocol.images import ImagesAdapter

        return ImagesAdapter(face_path="/v1/images/generations")

    def _target(self) -> RouteTarget:
        return RouteTarget(
            endpoint_id=1,
            deployment_id="dep-1",
            api_base="http://upstream",
            path=None,
            served_model="internal-m1",
            engine_type="vllm",
            weight=1,
            priority=0,
        )

    async def test_json_without_model_passthrough_raw(self):
        """无 model 键的 JSON 响应（官方图片形状）：校验后原始字节透传，免重序列化。"""
        payload_bytes = json.dumps({"created": 1700000000, "data": [{"b64_json": self._PNG}]}).encode()
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, content=payload_bytes, headers={"content-type": "application/json"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        try:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"model": "m1", "prompt": "a cat", "n": 2}
            )
        finally:
            await client.aclose()
        assert result.raw == payload_bytes
        assert result.raw_content_type == "application/json"
        assert result.usage == {"images": 1, "image_size": "", "image_sizes": {"1x1": 1}}
        assert captured["content"]  # 请求体已发出

    @pytest.mark.parametrize("stream", [False, True])
    async def test_json_with_model_rewrites_alias(self, stream):
        """上游忽略 stream 时也要改写别名。token 留作对账，按张计费的字段不能被覆盖。"""
        upstream_usage = {
            "input_tokens": 32,
            "input_tokens_details": {"text_tokens": 20, "image_tokens": 12, "cached_tokens": 1},
            "output_tokens": 10,
            "total_tokens": 42,
            "images": 99,
            "image_size": "9000x9000",
            "seconds": 24,
            "cached_tokens": True,
            "prompt_tokens": "invalid",
            "completion_tokens": 2**40,
            "output_tokens_details": {"image_tokens": 10, "text": "sensitive content"},
        }

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "model": "internal-m1",
                    "created": 1700000000,
                    "data": [{"url": "https://cdn.example.org/example.png"}, {"b64_json": self._PNG}],
                    "usage": upstream_usage,
                },
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        try:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"model": "m1", "prompt": "a cat", "stream": stream}
            )
        finally:
            await client.aclose()
        assert result.raw is None
        assert result.body["model"] == "m1"
        assert result.body["usage"] == upstream_usage
        assert "upstream_usage" not in result.body
        assert result.usage == {
            "images": 1,
            "image_size": "",
            "image_sizes": {"": 1},
            "upstream_usage": upstream_usage,
        }

    @pytest.mark.parametrize("vendor", [False, True])
    async def test_image_edit_stream_batches(self, vendor):
        from llmpod.apps.proxyserver.protocol.images import ImagesAdapter

        item = {"url": "https://cdn.example.org/img.png"}
        usage = {"input_tokens": 42, "output_tokens": 20, "input_tokens_details": {"image_tokens": 30}}
        if vendor:
            frame = {
                "object": "image.edit.chunk",
                "type": "image",
                "model": "internal-m1",
                "data": [item, {}, item, item],
                "usage": usage,
            }
            wire = f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n"
        else:
            frame = {**item, "model": "internal-m1", "usage": usage}
            wire = f"event: image_edit.completed\ndata: {json.dumps(frame)}\n\n" * 3

        def handler(request):
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await ImagesAdapter(face_path="/v1/images/edits").forward(
                client, self._target(), alias_name="m1", payload={"stream": True, "n": "2"}
            )
            terminal = [ev async for ev in result.stream if ev.finish_reason == "stop"]
        assert [ev.usage["images"] for ev in terminal] == ([2] if vendor else [1, 2, 2])
        assert terminal[-1].usage["upstream_usage"] == usage
        assert b"internal-m1" not in terminal[-1].wire
        if not vendor:
            assert b"event: image_edit.completed" in terminal[-1].wire
            assert b'"type": "image_edit.completed"' in terminal[-1].wire

    @pytest.mark.parametrize(
        "engine_type, quality, expect_quality",
        [
            ("sglang", "standard", None),
            ("sglang", "hd", None),
            ("sglang", "high", "high"),
            ("sglang", "lossless", "lossless"),
            ("vllm", "standard", "standard"),
        ],
    )
    async def test_sglang_quality_normalized(self, engine_type, quality, expect_quality):
        """SGLang 只认 exact/lossless/high；OpenAI 风格值被剔除以免上游 500。"""
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"created": 1700000000, "data": [{"b64_json": self._PNG}]})

        target = replace(self._target(), engine_type=engine_type)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10) as client:
            await self._adapter().forward(
                client,
                target,
                alias_name="m1",
                payload={"model": "m1", "prompt": "cat", "quality": quality},
            )
        assert captured["body"].get("quality") == expect_quality

    @pytest.mark.parametrize(
        "payload, expect_format",
        [
            ({"model": "m1", "prompt": "cat"}, "b64_json"),
            ({"model": "m1", "prompt": "cat", "response_format": "url"}, "url"),
        ],
    )
    async def test_sglang_response_format_defaults_b64(self, payload, expect_format):
        """SGLang 缺省 response_format=url 且未配云存储必 400；缺省补 b64_json，显式传值保留。"""
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"created": 1700000000, "data": [{"b64_json": self._PNG}]})

        target = replace(self._target(), engine_type="sglang")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10) as client:
            await self._adapter().forward(client, target, alias_name="m1", payload=payload)
        assert captured["body"].get("response_format") == expect_format

    @pytest.mark.parametrize("index_key", ["index", "image_index"])
    async def test_repeated_and_incomplete_stream_completions(self, index_key):
        """显式编号重复只计一次，空行前断流视为未交付。"""

        def frame(index):
            image = {"type": "image_generation.completed", index_key: index, "b64_json": self._PNG}
            return f"data: {json.dumps(image)}\n\n"

        def handler(request):
            wire = frame(0) + frame(0) + frame(1) + frame(2).rstrip()
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"stream": True, "n": 3}
            )
            counts = [event.usage["images"] async for event in result.stream if event.usage]
        assert counts == [1, 1, 2]

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.parametrize("zipped", [False, True])
    async def test_file_mode_binary_passthrough_with_disposition(self, stream, zipped):
        """file 的单图、zip 和降级均按实收张数结算，保留附件头。"""
        png = base64.b64decode(self._PNG)
        payload = png
        if zipped:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("image_0.png", png)
                archive.writestr("image_1.png", png)
                archive.writestr("bad.png", b"not an image")
                archive.writestr("metadata.json", b"{}")
            payload = buf.getvalue()
        mime = "application/zip" if zipped else "image/png"
        disposition = 'attachment; filename="img.zip"' if zipped else 'attachment; filename="img.png"'

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=payload,
                headers={"content-type": mime, "content-disposition": disposition},
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        try:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"n": 3, "response_format": "file", "stream": stream}
            )
        finally:
            await client.aclose()
        assert result.raw == payload
        assert result.raw_content_type == mime
        assert result.raw_headers == {"content-disposition": disposition}
        count = 2 if zipped else 1
        assert result.usage == {"images": count, "image_size": "", "image_sizes": {"1x1": count}}

    @pytest.mark.parametrize(
        ("mime", "content"),
        [
            ("image/png", b""),
            ("image/png", b"not an image"),
            ("application/zip", b"PK..broken"),
            ("application/octet-stream", b'{"error": "no image"}'),
            ("text/html", b"failure"),
        ],
    )
    async def test_non_image_binary_response_is_error(self, mime, content):
        def handler(request):
            return httpx.Response(200, content=content, headers={"content-type": mime})

        adapter = self._adapter()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(adapter.upstream_errors):
                await adapter.forward(client, self._target(), alias_name="m1", payload={"response_format": "file"})


@pytest.mark.parametrize("buffer", [bytes, bytearray])
def test_large_wire_json_preserves_extensions_and_encoding_errors(buffer):
    from llmpod.apps.proxyserver.protocol.base import json_payload
    from llmpod.apps.proxyserver.encoding import parse_wire_json

    payload = {"image": "x" * (512 * 1024), "中文": "😀", "ids": [2**80, 1.25], "ext": None}
    assert parse_wire_json(buffer(json_payload(payload))) == payload
    with pytest.raises(json.JSONDecodeError):
        parse_wire_json(buffer(json_payload(payload)[:-1]))
    payload["bad"] = "\ud800"
    assert parse_wire_json(buffer(json.dumps(payload).encode())) == payload
    assert json_payload(payload) == json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf8", "surrogatepass"
    )


class TestImagesResponseShaping:
    """图像响应整形：剔除 data[*].file_path，保留其余扩展字段；响应体超上限归一上游异常。"""

    _PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="

    def _adapter(self):
        from llmpod.apps.proxyserver.protocol.images import ImagesAdapter

        return ImagesAdapter(face_path="/v1/images/generations")

    def _target(self) -> RouteTarget:
        return RouteTarget(
            endpoint_id=1,
            deployment_id="dep-1",
            api_base="http://upstream",
            path=None,
            served_model="internal-m1",
            engine_type="vllm",
            weight=1,
            priority=0,
        )

    async def test_file_path_stripped_from_json_with_model(self):
        def handler(request):
            return httpx.Response(
                200,
                json={
                    "model": "internal-m1",
                    "data": [{"b64_json": self._PNG, "file_path": "/outputs/x.png", "size": "1024x1024"}],
                    "peak_memory_mb": 12.5,
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"model": "m1", "prompt": "cat"}
            )
        assert result.body["model"] == "m1"
        assert "file_path" not in result.body["data"][0]
        assert result.body["data"][0]["b64_json"] == self._PNG
        assert result.body["data"][0]["size"] == "1024x1024"
        assert result.body["peak_memory_mb"] == 12.5

    async def test_file_path_stripped_from_json_without_model(self):
        """无 model 键时原本走原始字节透传；存在 file_path 必须回整形 dict。"""
        payload = {
            "created": 1700000000,
            "data": [{"b64_json": self._PNG, "file_path": "/outputs/x.png"}],
        }

        def handler(request):
            return httpx.Response(200, json=payload)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"model": "m1", "prompt": "cat"}
            )
        assert result.raw is None
        assert "file_path" not in result.body["data"][0]
        assert result.body["data"][0]["b64_json"] == self._PNG

    async def test_file_path_stripped_from_sse_event(self):
        frame = {
            "type": "image_generation.completed",
            "model": "internal-m1",
            "b64_json": self._PNG,
            "file_path": "/outputs/x.png",
        }
        wire = f"data: {json.dumps(frame)}\n\n"

        def handler(request):
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await self._adapter().forward(
                client, self._target(), alias_name="m1", payload={"model": "m1", "stream": True}
            )
            events = [event async for event in result.stream]
        assert events
        assert b"file_path" not in events[0].wire
        assert b"/outputs/x.png" not in events[0].wire
        assert b'"model": "m1"' in events[0].wire

    async def test_oversized_response_raises_and_is_upstream_error(self, monkeypatch):
        from llmpod.apps.proxyserver.protocol.images import ImageResponseTooLarge

        adapter = self._adapter()
        monkeypatch.setattr(adapter, "max_response_bytes", 100)

        def handler(request):
            return httpx.Response(
                200,
                json={"data": [{"b64_json": self._PNG}], "pad": "x" * 200},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ImageResponseTooLarge):
                await adapter.forward(client, self._target(), alias_name="m1", payload={"model": "m1", "prompt": "cat"})
        assert ImageResponseTooLarge in adapter.upstream_errors

    async def test_declared_content_length_over_limit_fails_before_read(self):
        from llmpod.apps.proxyserver.protocol.images import ImageResponseTooLarge

        adapter = self._adapter()
        adapter.max_response_bytes = 10

        def handler(request):
            return httpx.Response(
                200,
                headers={"content-type": "application/json", "content-length": "999999999"},
                content=b"{}",
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ImageResponseTooLarge):
                await adapter.forward(client, self._target(), alias_name="m1", payload={"model": "m1", "prompt": "cat"})

    @pytest.mark.parametrize("stream", [False, True])
    async def test_chunked_overflow_stops_before_next_chunk(self, stream):
        from llmpod.apps.proxyserver.protocol.images import ImageResponseTooLarge

        adapter = self._adapter()
        adapter.max_response_bytes = 10

        async def chunks():
            yield b"data: "
            yield b"12345"
            pytest.fail("超限后仍在读取上游")

        mime = "text/event-stream" if stream else "application/json"
        upstream = httpx.Response(200, headers={"content-type": mime}, content=chunks())
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: upstream)) as client:
            with pytest.raises(ImageResponseTooLarge):
                await adapter.forward(client, self._target(), alias_name="m1", payload={"stream": stream})
        assert upstream.is_closed

    async def test_sse_overflow_after_preview_returns_error_event(self):
        adapter = self._adapter()
        preview = b'data: {"type":"image_generation.partial_image"}\n\n'
        adapter.max_response_bytes = len(preview)

        async def chunks():
            yield preview
            yield preview

        upstream = httpx.Response(200, headers={"content-type": "text/event-stream"}, content=chunks())
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: upstream)) as client:
            result = await adapter.forward(client, self._target(), alias_name="m1", payload={"stream": True})
            first, last = [event async for event in result.stream]
        assert b"partial_image" in first.wire
        assert last.upstream_error and b"event: error" in last.wire
        assert last.usage is None
        assert upstream.is_closed

    async def test_compressed_response_limited_by_decoded_size(self):
        import gzip

        from llmpod.apps.proxyserver.protocol.images import ImageResponseTooLarge

        adapter = self._adapter()
        adapter.max_response_bytes = 256
        body = gzip.compress(json.dumps({"data": [{"b64_json": self._PNG}], "pad": "x" * 300}).encode())
        assert len(body) < adapter.max_response_bytes

        async def chunks():
            yield body

        upstream = httpx.Response(
            200,
            headers={"content-encoding": "gzip", "content-type": "application/json", "content-length": str(len(body))},
            content=chunks(),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: upstream)) as client:
            with pytest.raises(ImageResponseTooLarge):
                await adapter.forward(client, self._target(), alias_name="m1", payload={})
        assert upstream.is_closed
