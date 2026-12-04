"""协议层 OpenAI Responses API（/v1/responses）转发与整形（原生直通，不翻译）。

假引擎经 httpx.MockTransport 注入。事件帧形状取自真机实测（vLLM 0.34.0，Qwen3.5
推理模型）与 SGLang 0.5.17 源码核实。锁定：请求 model 换 served_model；非流式
model 回写别名（其余透传）；流式携带 response 对象的事件回写别名；终态事件
（completed/incomplete/failed/done）抽 usage 与 finish_reason；usage 归一只做
字段改名（input→prompt/output→completion），绝不做求和（input_tokens 已含
cached，求和会双计）；无 [DONE] 尾哨兵（EOF 即流结束）。
"""

from __future__ import annotations

import json

import httpx
import pytest

from llmpod.apps.proxyserver.protocol import OpenAIResponsesAdapter
from llmpod.apps.proxyserver.snapshot import RouteTarget


def _target(api_key=None) -> RouteTarget:
    return RouteTarget(
        endpoint_id=1,
        deployment_id="dep-1",
        api_base="http://engine.test",
        path="/v1/responses",
        served_model="internal-qwen3",
        engine_type="vllm",
        weight=1,
        priority=0,
        protocol="responses",
        api_key=api_key,
    )


def _responses_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)


def _payload(model="internal-qwen3", **ovr) -> dict:
    base = {
        "model": model,
        "input": [{"type": "message", "role": "user", "content": "ping"}],
        "store": False,
    }
    base.update(ovr)
    return base


def _usage() -> dict:
    # 真机实测形状（vLLM 0.34.0）：input_tokens 已含 cached 子集，output 已含 reasoning
    return {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 40},
        "output_tokens": 5,
        "output_tokens_details": {"reasoning_tokens": 3},
        "total_tokens": 105,
    }


def _sse_frame(event: dict) -> bytes:
    name = event.get("type") or "event"
    return f"event: {name}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


class TestNonStreamResponses:
    async def test_model_rewrite_and_usage_alias(self):
        seen = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            seen["url"] = str(request.url)
            return httpx.Response(
                200,
                json={
                    "id": "resp_1",
                    "object": "response",
                    "model": "internal-qwen3",
                    "status": "completed",
                    "output": [
                        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "hi"}]}
                    ],
                    "usage": _usage(),
                    "engine_private": "leak",  # 未知字段 → 透传
                },
            )

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler),
            _target(),
            alias_name="qwen3-8b",
            payload=_payload(model="qwen3-8b"),
        )

        assert seen["url"].endswith("/v1/responses")
        assert seen["body"]["model"] == "internal-qwen3"  # 请求侧换内部名
        assert seen["body"]["store"] is False  # 其余请求体透传（不注入任何字段）
        assert result.body["model"] == "qwen3-8b"  # 响应侧回写别名
        assert result.body["engine_private"] == "leak"
        # usage 归一：同义改名，无求和（input 100 含 cached 40，prompt 不得变 140）
        assert result.usage["prompt_tokens"] == 100
        assert result.usage["completion_tokens"] == 5
        assert result.usage["total_tokens"] == 105
        assert result.usage["input_tokens_details"]["cached_tokens"] == 40  # 细分原样保留
        assert result.finish_reason == "stop"

    async def test_incomplete_reason_kept(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "id": "resp_2",
                    "object": "response",
                    "model": "internal-qwen3",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "usage": _usage(),
                },
            )

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload()
        )
        assert result.finish_reason == "max_output_tokens"

    async def test_non_object_response_passthrough_not_crash(self):
        """200 但顶层非对象（标量）→ 原样透传、不崩、usage=None。"""

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json="scalar")

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload()
        )
        assert result.body == "scalar"
        assert result.usage is None

    async def test_engine_error_raises_http_error(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "rate limited", "type": "rate_limit_error"}})

        with pytest.raises(httpx.HTTPStatusError):
            await OpenAIResponsesAdapter().forward(
                _responses_client(handler), _target(), alias_name="a", payload=_payload()
            )

    async def test_bearer_auth_header(self):
        seen = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json={"id": "r", "object": "response", "model": "m", "status": "completed"})

        await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(api_key="sk-ext"), alias_name="a", payload=_payload()
        )
        assert seen["auth"] == "Bearer sk-ext"


class TestStreamResponses:
    async def test_event_flow_rewrite_and_extraction(self):
        """全事件流：created→in_progress→reasoning delta→output_text delta→completed。"""

        async def handler(request: httpx.Request) -> httpx.Response:
            events = [
                {
                    "type": "response.created",
                    "response": {"id": "resp_s", "model": "internal-qwen3", "status": "in_progress", "usage": None},
                },
                {
                    "type": "response.in_progress",
                    "response": {"id": "resp_s", "model": "internal-qwen3", "status": "in_progress"},
                },
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {"id": "rs_1", "type": "reasoning", "status": "in_progress"},
                },
                {"type": "response.reasoning_text.delta", "item_id": "rs_1", "delta": "思考"},
                {
                    "type": "response.output_text.delta",
                    "item_id": "msg_1",
                    "delta": "答案",
                },
                {
                    "type": "response.function_call_arguments.delta",
                    "item_id": "fc_1",
                    "delta": '{"x":',
                },
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_s",
                        "model": "internal-qwen3",
                        "status": "completed",
                        "usage": _usage(),
                    },
                },
            ]
            return httpx.Response(
                200, content=b"".join(_sse_frame(e) for e in events), headers={"content-type": "text/event-stream"}
            )

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="qwen3-8b", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]

        assert len(events) == 7
        # 携带 response 对象的事件：model 回写别名
        created_payload = json.loads(events[0].wire.decode().split("data: ", 1)[1])
        assert created_payload["response"]["model"] == "qwen3-8b"
        completed_payload = json.loads(events[-1].wire.decode().split("data: ", 1)[1])
        assert completed_payload["response"]["model"] == "qwen3-8b"
        # 帧的 event: 行保留原名
        assert events[0].wire.decode().startswith("event: response.created\n")
        # item 事件不含 model，原样透传（无 response 对象）
        item_payload = json.loads(events[2].wire.decode().split("data: ", 1)[1])
        assert item_payload["item"]["id"] == "rs_1"
        # 文本/计费增量分类
        assert events[3].billable_text == "思考" and events[3].text is None
        assert events[4].text == "答案" and events[4].billable_text is None
        assert events[5].billable_text == '{"x":'
        # 终态事件：usage + finish_reason
        assert events[-1].usage["prompt_tokens"] == 100
        assert events[-1].usage["completion_tokens"] == 5
        assert events[-1].finish_reason == "stop"
        # 中途事件无 usage（response.usage=None → None）
        assert events[0].usage is None
        # 无 [DONE] 尾哨兵：最后一帧就是终态事件
        assert b"[DONE]" not in events[-1].wire

    async def test_incomplete_terminal_reason(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            events = [
                {
                    "type": "response.created",
                    "response": {"id": "r", "model": "m", "status": "in_progress"},
                },
                {
                    "type": "response.incomplete",
                    "response": {
                        "id": "r",
                        "model": "m",
                        "status": "incomplete",
                        "incomplete_details": {"reason": "max_output_tokens"},
                        "usage": _usage(),
                    },
                },
            ]
            return httpx.Response(
                200, content=b"".join(_sse_frame(e) for e in events), headers={"content-type": "text/event-stream"}
            )

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]
        assert events[-1].finish_reason == "max_output_tokens"
        assert events[-1].usage is not None

    async def test_failed_terminal_reports_upstream_error(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            events = [
                {"type": "response.created", "response": {"id": "r", "model": "m", "status": "in_progress"}},
                {
                    "type": "response.failed",
                    "response": {"id": "r", "model": "m", "status": "failed", "usage": None},
                },
            ]
            return httpx.Response(
                200, content=b"".join(_sse_frame(e) for e in events), headers={"content-type": "text/event-stream"}
            )

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]
        assert events[-1].upstream_error == "response.failed"
        assert events[-1].finish_reason == "error"

    async def test_error_event_reports_upstream_error(self):
        """SGLang/网关层 error 事件（type 以 .error 结尾）→ upstream_error。"""

        async def handler(request: httpx.Request) -> httpx.Response:
            body = b'event: response.error\ndata: {"type":"response.error","error":"bad"}\n\n'
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]
        assert events[0].upstream_error == "bad"

    async def test_legacy_done_sentinel_swallowed(self):
        """个别第三方兼容网关在终态事件后照 chat 面习惯补发 data: [DONE]。

        Responses 规范没有 [DONE] 尾哨兵，vLLM/SGLang 都不发；收到时吞掉并结束
        流（不能让 json.loads 抛 JSONDecodeError 打断已收完终态事件的请求）。
        """

        async def handler(request: httpx.Request) -> httpx.Response:
            body = (
                b'event: response.created\ndata: {"type":"response.created","response":{"id":"r","model":"m"}}\n\n'
                b'event: response.completed\ndata: {"type":"response.completed","response":{"id":"r","model":"m",'
                b'"status":"completed","usage":{"input_tokens":9,"output_tokens":1,"total_tokens":10}}}\n\n'
                b"data: [DONE]\n\n"
            )
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]
        # 终态事件已收完：usage/finish_reason 就位，[DONE] 不进转发帧也不打断流
        assert len(events) == 2
        assert events[-1].finish_reason == "stop"
        assert events[-1].usage["total_tokens"] == 10
        assert b"[DONE]" not in b"".join(ev.wire for ev in events)

    async def test_event_name_only_frame_type_backfilled(self):
        """type 只在 event: 行、data 里缺失 → 用 event 名回填 type（宽容上游差异）。"""

        async def handler(request: httpx.Request) -> httpx.Response:
            events = [
                {"type": "response.created", "response": {"id": "r", "model": "m", "status": "in_progress"}},
                {"type": "response.completed", "response": {"id": "r", "model": "m", "status": "completed"}},
            ]
            # 第二帧抹掉 type，只留 event: 行
            frames = [_sse_frame(events[0])]
            raw = json.dumps({k: v for k, v in events[1].items() if k != "type"})
            frames.append(f"event: response.completed\ndata: {raw}\n\n".encode())
            return httpx.Response(200, content=b"".join(frames), headers={"content-type": "text/event-stream"})

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]
        assert events[-1].finish_reason == "stop"  # event 名兜底识别终态
        wire = json.loads(events[-1].wire.decode().split("data: ", 1)[1])
        assert wire["type"] == "response.completed"  # 回写进转发帧

    async def test_malformed_data_passthrough_not_crash(self):
        """data 非对象（标量）→ 原样透传、不解析、不崩溃。"""

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=b'event: response.created\ndata: "oops"\n\n',
                headers={"content-type": "text/event-stream"},
            )

        result = await OpenAIResponsesAdapter().forward(
            _responses_client(handler), _target(), alias_name="a", payload=_payload(stream=True)
        )
        events = [ev async for ev in result.stream]
        assert events[0].usage is None
        assert b'"oops"' in events[0].wire
