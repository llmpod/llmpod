"""驱动的计时与错误路径：对受控 HTTP 上游逐形状验证。

上游的每个 chunk 何时发是已知常量，所以这里测出来的 TTFT / 完整耗时可以精确对拍
（见 _bench_server.TOLERANCE）。本文件不打真实模型、也不经过真实网关。
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from llmpod.apps.manager.benchmark import driver
from llmpod.apps.manager.benchmark.contract import CallResult, RequestSample
from llmpod.apps.manager.benchmark.driver import (
    ERROR_CONNECT,
    ERROR_HTTP_STATUS,
    ERROR_PROTOCOL,
    ERROR_TIMEOUT,
    RequestSpec,
    execute_request,
)
from llmpod.apps.manager.benchmark.stats import RunCollector
from tests.unit import _bench_server as srv

TOL = srv.TOLERANCE
USAGE = {"prompt_tokens": 1000, "completion_tokens": 8, "total_tokens": 1008}
PATH = "/v1/chat/completions"


class Clock:
    """与驱动约定的时钟：返回相对起点的毫秒偏移。"""

    def __init__(self) -> None:
        self.origin = time.monotonic()

    def now_ms(self) -> float:
        return (time.monotonic() - self.origin) * 1000.0


@pytest.fixture
async def server():
    server = await srv.ScriptedServer.start()
    yield server
    await server.stop()


@pytest.fixture
async def client(server):
    async with httpx.AsyncClient(base_url=server.base_url, timeout=httpx.Timeout(5.0)) as client:
        yield client


def _spec(stream: bool = True, messages: list[dict] | None = None) -> RequestSpec:
    return RequestSpec(
        model="bench-model", messages=messages or [{"role": "user", "content": "你好"}], max_tokens=32, stream=stream
    )


def _sample() -> RequestSample:
    return RequestSample(request_uid="u1")


async def _run(client, spec, *, request_seconds: float = 30.0, sink=None):
    clock = Clock()
    sample = _sample()
    await execute_request(client, spec, sample, now_ms=clock.now_ms, request_seconds=request_seconds, sink=sink)
    return sample


class TestStreamingTiming:
    """首 Token 延迟 = 派发到首个有效内容；完整耗时 = 派发到流结束。"""

    async def test_ttft_excludes_role_frame(self, server, client):
        """role 帧在 50ms 处单独到，首个内容在 150ms 处：TTFT 取内容的时刻，不是 role 帧的。"""
        server.on(
            PATH,
            _reply(srv.sse(ttfb=0.05, role_frame_lead=0.10, texts=["a", "b"], interval=0.10)),
        )
        sample = await _run(client, _spec())
        assert sample.status == "succeeded"
        assert sample.ttft_ms == pytest.approx(150, abs=TOL * 1000)
        assert sample.total_ms == pytest.approx(350, abs=TOL * 1000)
        assert sample.last_content_ms - sample.first_content_ms == pytest.approx(100, abs=TOL * 1000)

    async def test_ttft_when_role_frame_arrives_with_content(self, server, client):
        """role 帧与首内容同一时刻到：TTFT 就是那个时刻，不多等也不提前。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.05, texts=["a"], interval=0.10)))
        sample = await _run(client, _spec())
        assert sample.ttft_ms == pytest.approx(50, abs=TOL * 1000)

    async def test_first_and_last_content_are_distinct(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.02, texts=["x"] * 5, interval=0.03)))
        sample = await _run(client, _spec())
        assert sample.first_content_ms < sample.last_content_ms < sample.end_ms

    async def test_reasoning_is_first_token(self, server, client):
        """思考内容算首 Token，不是等可见答案。"""
        server.on(
            PATH,
            _reply(srv.sse(ttfb=0.02, reasoning=["思", "考"], texts=["答"], interval=0.05)),
        )
        sample = await _run(client, _spec())
        assert sample.status == "succeeded"
        assert sample.ttft_ms == pytest.approx(20, abs=TOL * 1000)

    async def test_request_carries_model_messages_and_usage_flag(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"])))
        await _run(client, _spec())
        sent = server.requests[0]
        body = json.loads(sent["body"])
        assert sent["path"] == PATH
        assert body["model"] == "bench-model"
        assert body["stream"] is True
        assert body["stream_options"] == {"include_usage": True}
        assert body["max_tokens"] == 32
        assert body["messages"][0]["content"] == "你好"


class TestStreamingUsage:
    async def test_usage_from_protocol(self, server, client):
        server.on(
            PATH,
            _reply(
                srv.sse(
                    ttfb=0.0, texts=["ok"], usage={"prompt_tokens": 4321, "completion_tokens": 77, "total_tokens": 4398}
                )
            ),
        )
        sample = await _run(client, _spec())
        assert sample.usage_source == "protocol"
        assert sample.input_tokens == 4321
        assert sample.output_tokens == 77

    async def test_cached_tokens_from_protocol(self, server, client):
        usage = {
            "prompt_tokens": 1000,
            "completion_tokens": 5,
            "total_tokens": 1005,
            "prompt_tokens_details": {"cached_tokens": 600},
        }
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"], usage=usage)))
        sample = await _run(client, _spec())
        assert sample.cached_tokens == 600

    async def test_missing_usage_falls_back_to_estimate(self, server, client):
        """上游没报 usage：按已收内容估算，并标明是估算。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["abcd", "efgh"], usage=None)))
        sample = await _run(client, _spec())
        assert sample.usage_source == "estimated"
        assert sample.output_tokens == 2  # 8 个 ASCII 字符，4 字符 1 token
        assert sample.input_tokens == 2  # "你好" 是 2 个非 ASCII 字符，每字 1 token

    async def test_empty_stream_usage_is_missing(self, server, client):
        """走完了但没有任何内容也没有 usage：没有依据可估，记缺失而不是 0。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=[], usage=None)))
        sample = await _run(client, _spec())
        assert sample.status == "succeeded"
        assert sample.usage_source == "missing"
        assert sample.input_tokens is None and sample.output_tokens is None


class TestStreamTokenCallback:
    """实时层出口：每个内容增量到达即回调（时刻 + 估算 token），不等请求结束。"""

    async def test_callback_fires_per_content_delta(self, server, client):
        """两个内容片 → 两次回调，时刻与首/末内容同钟，token 按字符估算。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.02, texts=["abcd", "efgh"], interval=0.10)))
        events: list[tuple[float, int]] = []
        clock = Clock()
        sample = _sample()

        async def run() -> None:
            await execute_request(
                client,
                _spec(),
                sample,
                now_ms=clock.now_ms,
                request_seconds=30.0,
                on_stream_tokens=lambda at, tokens: events.append((at, tokens)),
            )

        await run()
        assert sample.status == "succeeded"
        assert [tokens for _at, tokens in events] == [1, 1]  # 各 4 个 ASCII 字符
        # 回调时刻与首/末内容时刻同一时钟：首回调≈TTFT，两次回调间隔≈片间隔
        assert events[0][0] == pytest.approx(sample.first_content_ms, abs=TOL * 1000)
        assert events[1][0] - events[0][0] == pytest.approx(100, abs=TOL * 1000 * 2)

    async def test_callback_emits_zero_aggregation_bias(self, server, client):
        """估算按请求内累计取整、只发增量：逐片取整的向上偏差（Σceil ≥ ceil(Σ)）归零。

        五个 1 字符片按整段估算为 2，首片到达就有回调。
        """
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=list("abcde"), interval=0.01)))
        events: list[tuple[float, int]] = []
        clock = Clock()
        sample = _sample()
        await execute_request(
            client,
            _spec(),
            sample,
            now_ms=clock.now_ms,
            request_seconds=30.0,
            on_stream_tokens=lambda at, tokens: events.append((at, tokens)),
        )
        assert sample.status == "succeeded"
        assert [tokens for _at, tokens in events] == [1, 0, 0, 0, 1]
        assert events[0][0] == sample.first_content_ms

    async def test_callback_mixed_scripts_accumulate_separately(self, server, client):
        """ASCII 池按 4 字符取整、CJK 每字 1 token：混合流的合计等于两池之和。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ab中", "cd文"], interval=0.01, usage=None)))
        events: list[tuple[float, int]] = []
        clock = Clock()
        sample = _sample()
        await execute_request(
            client,
            _spec(),
            sample,
            now_ms=clock.now_ms,
            request_seconds=30.0,
            on_stream_tokens=lambda at, tokens: events.append((at, tokens)),
        )
        assert sample.status == "succeeded"
        # ascii 池 4 字符 → 1；CJK 2 字 → 2；合计 3
        assert sum(tokens for _at, tokens in events) == sample.output_tokens == 3

    async def test_no_callback_for_non_streaming(self, server, client):
        """非流式没有增量：不回调（实时层对流式才有意义）。"""
        server.on(PATH, _reply(srv.json_completion(content="完整回答", usage=USAGE)))
        events: list[tuple[float, int]] = []
        clock = Clock()
        sample = _sample()
        await execute_request(
            client,
            _spec(stream=False),
            sample,
            now_ms=clock.now_ms,
            request_seconds=30.0,
            on_stream_tokens=lambda at, tokens: events.append((at, tokens)),
        )
        assert events == []
        collector = RunCollector(window_ms=10_000)
        collector.record(sample)
        stats = collector.timeline(1000)[0].stats
        assert stats.output_throughput == USAGE["completion_tokens"]
        assert stats.live_output_tokens == 0 and stats.live_ttft_ms.p95 is None
        assert stats.ttft_ms.p95 is None and stats.avg_generation_speed is None
        assert stats.live_avg_generation_speed is None and stats.mean_total_ms is not None

    async def test_callback_keeps_firing_before_failure(self, server, client):
        """中途断流的请求：已到达的增量照样回调过（实时层含最终失败请求的已收部分）。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.02, texts=["abcd", "efgh"], interval=0.05, truncate_after=1)))
        events: list[tuple[float, int]] = []
        clock = Clock()
        sample = _sample()
        await execute_request(
            client,
            _spec(),
            sample,
            now_ms=clock.now_ms,
            request_seconds=30.0,
            on_stream_tokens=lambda at, tokens: events.append((at, tokens)),
        )
        assert sample.status == "failed"
        assert [tokens for _at, tokens in events] == [1]


class TestNonStreaming:
    async def test_non_streaming_has_total_but_no_ttft(self, server, client):
        server.on(PATH, _reply(srv.json_completion(content="完整回答", ttfb=0.12, usage=USAGE)))
        sample = await _run(client, _spec(stream=False))
        assert sample.status == "succeeded"
        assert sample.first_content_ms is None
        assert sample.ttft_ms is None
        assert sample.total_ms == pytest.approx(120, abs=TOL * 1000)
        assert sample.usage_source == "protocol"
        assert sample.input_tokens == 1000 and sample.output_tokens == 8

    async def test_non_streaming_without_usage_is_estimated(self, server, client):
        server.on(PATH, _reply(srv.json_completion(content="a complete answer", usage=None)))
        sample = await _run(client, _spec(stream=False))
        assert sample.usage_source == "estimated"
        assert sample.output_tokens == 5  # 17 个 ASCII 字符，4 字符 1 token

    async def test_non_streaming_request_has_no_stream_flag(self, server, client):
        server.on(PATH, _reply(srv.json_completion()))
        await _run(client, _spec(stream=False))
        body = json.loads(server.requests[0]["body"])
        assert body["stream"] is False
        assert "stream_options" not in body


class TestErrorPaths:
    async def test_gateway_timeout_code_is_kept_in_detail(self, server, client):
        """网关首字节墙钟 504：错误类别是 http_status，摘要里带着可归因的 code。"""
        server.on(PATH, _reply(srv.gateway_error(504, "upstream_timeout", "upstream timeout")))
        sample = await _run(client, _spec())
        assert sample.status == "failed"
        assert sample.error_kind == ERROR_HTTP_STATUS
        assert sample.http_status == 504
        assert "upstream_timeout" in sample.error_detail

    async def test_gateway_circuit_open_code_is_kept_in_detail(self, server, client):
        server.on(PATH, _reply(srv.gateway_error(503, "no_available_endpoint", "no available endpoint")))
        sample = await _run(client, _spec())
        assert sample.http_status == 503
        assert "no_available_endpoint" in sample.error_detail

    async def test_upstream_rejection_passthrough(self, server, client):
        server.on(PATH, _reply(srv.gateway_error(400, "upstream_rejected", "context length exceeded")))
        sample = await _run(client, _spec())
        assert sample.http_status == 400
        assert "context length exceeded" in sample.error_detail

    async def test_truncated_stream_is_protocol_error(self, server, client):
        """没见到 [DONE] 连接就关了：协议错误，但已收到的计时保留。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.02, texts=["partial"], include_done=False)))
        sample = await _run(client, _spec())
        assert sample.status == "failed"
        assert sample.error_kind == ERROR_PROTOCOL
        assert sample.first_content_ms is not None

    async def test_connection_cut_mid_stream(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.02, texts=["a", "b", "c"], interval=0.02, truncate_after=1)))
        sample = await _run(client, _spec())
        assert sample.status == "failed"
        assert sample.error_kind == ERROR_PROTOCOL
        assert sample.first_content_ms is not None

    async def test_error_event_inside_stream(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["x", "y"], error_at="1")))
        sample = await _run(client, _spec())
        assert sample.status == "failed"
        assert sample.error_kind == ERROR_PROTOCOL
        assert "engine exploded" in sample.error_detail

    async def test_error_event_at_start_counts_as_failure_not_empty_success(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["x"], error_at="0")))
        sample = await _run(client, _spec())
        assert sample.status == "failed"

    async def test_wrong_content_type(self, server, client):
        server.on(PATH, _reply(srv.wrong_content_type()))
        sample = await _run(client, _spec())
        assert sample.error_kind == ERROR_PROTOCOL

    async def test_non_streaming_non_json_body_is_protocol_error(self, server, client):
        """非流式 200 但响应体不是 JSON：记协议失败，不让异常逃出驱动。

        逃出去的话样本停在默认的「成功」——一次上游故障被算成成功；异常还会继续向上，
        把整个 run 判成执行器错误。
        """
        server.on(PATH, _reply(srv.non_json_body()))
        sample = await _run(client, _spec(stream=False))
        assert sample.status == "failed"
        assert sample.error_kind == ERROR_PROTOCOL
        assert "不是合法 JSON" in sample.error_detail

    async def test_read_timeout(self, server, client):
        server.on(PATH, _reply(srv.hang(3.0)))
        async with httpx.AsyncClient(base_url=server.base_url, timeout=httpx.Timeout(0.15)) as short:
            sample = await _run(short, _spec())
        assert sample.error_kind == ERROR_TIMEOUT
        assert sample.status == "failed"

    async def test_request_wall_clock_timeout(self, server, client):
        """单请求总墙钟由驱动强制，比读超时先到时计超时。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["a"] * 200, interval=0.02)))
        clock = Clock()
        sample = _sample()
        spec = _spec()
        started = time.monotonic()
        await execute_request(client, spec, sample, now_ms=clock.now_ms, request_seconds=0.2)
        assert sample.status == "failed"
        assert sample.error_kind == ERROR_TIMEOUT
        assert "总墙钟" in sample.error_detail
        # 到点就返回，不会陪着一个 4 秒的流跑完
        assert time.monotonic() - started < 1.5
        assert sample.end_ms - sample.dispatch_ms == pytest.approx(200, abs=150)

    async def test_connect_failure(self, server, client):
        """连不上网关：建连失败。用一个刚关掉的服务器地址。"""
        dead = await srv.ScriptedServer.start()
        dead_url = dead.base_url
        await dead.stop()
        async with httpx.AsyncClient(base_url=dead_url, timeout=httpx.Timeout(2.0)) as c:
            sample = await _run(c, _spec())
        assert sample.error_kind == ERROR_CONNECT
        assert sample.status == "failed"

    async def test_error_detail_is_truncated(self, server, client):
        server.on(PATH, _reply(srv.gateway_error(500, "bad_gateway", "x" * 5000)))
        sample = await _run(client, _spec())
        assert len(sample.error_detail) <= 301


class TestRequestIds:
    async def test_gateway_request_id_is_captured(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"], request_id="abc123")))
        sample = await _run(client, _spec())
        assert sample.gateway_request_id == "abc123"

    async def test_missing_request_id_is_none(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"], request_id=None)))
        sample = await _run(client, _spec())
        assert sample.gateway_request_id is None


def _reply(reply: srv.Reply) -> object:
    async def handler(_payload: dict, _headers: dict) -> srv.Reply:
        return reply

    return handler


class TestCancellation:
    async def test_cancel_marks_sample_cancelled_and_reraises(self, server, client):
        """用户停止：样本记「已取消」不是失败，取消照常向上传播，计时停在取消那一刻。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.02, texts=["a", "b", "c"], interval=0.5)))
        clock = Clock()
        sample = _sample()
        task = asyncio.ensure_future(
            execute_request(client, _spec(), sample, now_ms=clock.now_ms, request_seconds=30.0)
        )
        await asyncio.sleep(0.12)  # 首内容已到，还在等后续块
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sample.status == "cancelled"
        assert sample.error_kind is None
        assert sample.first_content_ms is not None
        assert sample.end_ms is not None
        assert sample.end_ms >= sample.first_content_ms


def test_error_kind_vocabulary():
    """错误类别词表就是这四个；报告按它分桶。"""
    assert {ERROR_HTTP_STATUS, ERROR_TIMEOUT, ERROR_CONNECT, ERROR_PROTOCOL} == {
        "http_status",
        "timeout",
        "connect",
        "protocol",
    }


class TestResponseSink:
    """Coding Agent 会话执行器靠 sink 拿到完整响应：文本、思考、聚合后的工具调用。"""

    async def test_streaming_tool_call_is_assembled(self, server, client):
        """流式工具调用分片按 index 聚合成一次完整调用（形状照真实引擎）。"""
        server.on(PATH, _reply(srv.sse_tool_call(arguments='{"query": "login"}', argument_pieces=4)))
        sink = CallResult()
        sample = await _run(client, _spec(), sink=sink)
        assert sample.status == "succeeded"
        assert sample.finish_reason == "tool_calls"
        assert len(sink.tool_calls) == 1
        call = sink.tool_calls[0]
        assert call.id == "call_1"
        assert call.name == "search_files"
        assert json.loads(call.arguments) == {"query": "login"}
        assert sink.content == ""

    async def test_tool_arguments_count_as_first_token(self, server, client):
        """工具参数增量算首 Token：TTFT 取第一个参数增量到达的时刻。"""
        server.on(PATH, _reply(srv.sse_tool_call(argument_pieces=2)))
        sample = await _run(client, _spec())
        assert sample.ttft_ms is not None
        assert sample.first_content_ms is not None

    async def test_sink_gets_text_and_reasoning(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, reasoning=["想"], texts=["答"])))
        sink = CallResult()
        sample = await _run(client, _spec(), sink=sink)
        assert sink.content == "答"
        assert sink.reasoning == "想"
        assert sink.finish_reason == "stop"
        assert sample.saw_reasoning is True

    async def test_saw_reasoning_false_without_reasoning(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["答"])))
        sink = CallResult()
        sample = await _run(client, _spec(), sink=sink)
        assert sample.saw_reasoning is False
        assert sink.reasoning == ""

    async def test_sink_usage_is_available(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"])))
        sink = CallResult()
        await _run(client, _spec(), sink=sink)
        assert sink.usage is not None and sink.usage["prompt_tokens"] == 1000

    async def test_non_streaming_sink(self, server, client):
        message = {
            "role": "assistant",
            "content": "答案",
            "tool_calls": [{"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
        }
        server.on(PATH, _reply(srv.json_completion_with_message(message)))
        sink = CallResult()
        sample = await _run(client, _spec(stream=False), sink=sink)
        assert sample.status == "succeeded"
        assert sink.content == "答案"
        assert [(c.id, c.name, c.arguments) for c in sink.tool_calls] == [("c", "f", "{}")]
        assert sample.finish_reason == "stop"

    async def test_failed_call_leaves_sink_empty(self, server, client):
        """请求失败时 sink 不含任何可继续的内容——会话执行器据此终止会话。"""
        server.on(PATH, _reply(srv.gateway_error(400, "upstream_rejected", "bad")))
        sink = CallResult()
        sample = await _run(client, _spec(), sink=sink)
        assert sample.status == "failed"
        assert sink.tool_calls == [] and sink.content == ""

    async def test_without_sink_nothing_is_kept(self, server, client):
        """不传 sink（固定并发 / 阶梯）：照样采样，不保留内容。"""
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"])))
        sample = await _run(client, _spec())
        assert sample.status == "succeeded"


class TestAgentRequestFields:
    async def test_tools_and_choice_are_sent(self, server, client):
        server.on(PATH, _reply(srv.sse_tool_call()))
        tools = [{"type": "function", "function": {"name": "search_files", "parameters": {"type": "object"}}}]
        forced = {"type": "function", "function": {"name": "search_files"}}
        spec = RequestSpec(
            model="m",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=8,
            stream=True,
            tools=tools,
            tool_choice=forced,
            reasoning_effort="high",
        )
        await _run(client, spec)
        body = json.loads(server.requests[0]["body"])
        assert body["tools"] == tools
        assert body["tool_choice"] == forced
        assert body["reasoning_effort"] == "high"

    async def test_plain_request_has_no_agent_fields(self, server, client):
        server.on(PATH, _reply(srv.sse(ttfb=0.0, texts=["ok"])))
        await _run(client, _spec())
        body = json.loads(server.requests[0]["body"])
        for key in ("tools", "tool_choice", "reasoning_effort"):
            assert key not in body


def test_module_exports():
    assert callable(driver.execute_request)
    assert driver.RequestSpec(model="m", messages=[], max_tokens=1, stream=True).stream is True
