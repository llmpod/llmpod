"""HTTP 200 携带上游错误时，协议适配器应区分响应失败与正常完成。"""

import json

import httpx
import pytest

from llmpod.apps.proxyserver.protocol import ADAPTERS, UpstreamResponseError
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.config.operations import (
    ANTHROPIC_MESSAGES,
    OPENAI_AUDIO_SPEECH,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_CHAT,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_RESPONSES,
)

TARGET = RouteTarget(
    endpoint_id=1,
    deployment_id=None,
    api_base="http://engine.test",
    path=None,
    served_model="internal",
    engine_type="vllm",
    weight=1,
    priority=0,
)


async def _events(operation, content: bytes):
    def reply(request):
        return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        result = await ADAPTERS[operation].forward(client, TARGET, alias_name="public", payload={"stream": True})
        return [event async for event in result.stream]


@pytest.mark.parametrize("operation", list(ADAPTERS))
async def test_successful_http_response_with_error_is_not_a_success(operation):
    def reply(request):
        return httpx.Response(200, json={"error": {"message": "bad input", "code": "422"}})

    adapter = ADAPTERS[operation]
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(UpstreamResponseError) as raised:
            await adapter.forward(client, TARGET, alias_name="public", payload={})
    assert isinstance(raised.value, adapter.upstream_errors)
    assert raised.value.upstream_status == 422
    assert str(raised.value) == "bad input"


@pytest.mark.parametrize(
    ("operation", "error", "status"),
    [
        (OPENAI_CHAT, {"error": {"type": "invalid_request_error"}}, 400),
        (OPENAI_CHAT, {"object": "error", "code": 503}, 503),
        (OPENAI_CHAT, {"error": {"code": "context_length_exceeded", "status": 413}}, 413),
        (OPENAI_CHAT, {"choices": [{"finish_reason": "error"}]}, None),
        (OPENAI_CHAT, {"choices": [{"error": {"code": "content_policy_violation"}}]}, 400),
        (OPENAI_CHAT, {"error": "upstream 502"}, None),
        (OPENAI_CHAT, {"error": {"code": 10000, "message": "400 invalid param"}}, None),
        (ANTHROPIC_MESSAGES, {"type": "error", "error": {"type": "rate_limit_error"}}, 429),
        (OPENAI_RESPONSES, {"type": "error", "code": "context_length_exceeded"}, 400),
        (OPENAI_RESPONSES, {"type": "response.done", "response": {"status": "failed", "error": {"code": 502}}}, 502),
        (OPENAI_IMAGES_GENERATIONS, {"type": "image_generation.failed", "error": {"status": 422}}, 422),
        (OPENAI_AUDIO_TRANSCRIPTIONS, {"success": False, "status_code": "503"}, 503),
        (OPENAI_AUDIO_SPEECH, {"type": "speech.audio.error", "code": 429}, 429),
    ],
)
async def test_stream_body_status_uses_structured_fields_only(operation, error, status):
    content = b"data: " + json.dumps(error).encode() + b"\n\ndata: [DONE]\n\n"
    (event,) = await _events(operation, content)
    assert event.upstream_error and event.upstream_status == status
    assert event.wire and b"[DONE]" not in event.wire


@pytest.mark.parametrize("operation", [OPENAI_CHAT, OPENAI_RESPONSES, ANTHROPIC_MESSAGES, OPENAI_AUDIO_SPEECH])
async def test_named_error_event_preserves_wire_and_limits_log(operation):
    wire = b"event: error\ndata: " + b"x" * 1000 + b"\n\n"
    (event,) = await _events(operation, wire)
    assert event.wire == wire
    assert event.upstream_error == "x" * 300
    assert event.upstream_status is None


DELTA = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'


async def test_chat_premature_eof_does_not_fabricate_done():
    first, last = await _events(OPENAI_CHAT, DELTA)
    assert first.text == "hello"
    assert not last.wire and last.upstream_error and last.upstream_status is None


async def test_chat_error_after_delta_stops_even_when_done_follows():
    error = b'data: {"error":{"message":"bad input","code":422}}\n\n'
    first, last = await _events(OPENAI_CHAT, DELTA + error + b"data: [DONE]\n\n")
    assert first.text == "hello"
    assert last.wire == error and last.upstream_error == "bad input" and last.upstream_status == 422


@pytest.mark.parametrize("no_error", [b"null", b"false"])
async def test_chat_without_done_but_with_finish_reason_preserves_usage(no_error):
    tail = b'data: {"choices":[{"finish_reason":"length"}],"error":' + no_error + b"}\n\n"
    tail += b'data: {"usage":{"total_tokens":5}}\n\n'
    first, stop, usage, last = await _events(OPENAI_CHAT, DELTA + tail)
    assert first.text == "hello" and stop.finish_reason == "length"
    assert usage.usage == {"total_tokens": 5}
    assert last.wire == b"data: [DONE]\n\n" and not last.upstream_error


async def test_chat_non_stream_choice_reports_failure():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": [{"finish_reason": "error"}]}))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(UpstreamResponseError):
            await ADAPTERS[OPENAI_CHAT].forward(client, TARGET, alias_name="public", payload={})


async def test_chat_client_disconnect_closes_upstream_without_reading_eof():
    class LiveStream(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield DELTA
            raise AssertionError("client stopped reading")

        async def aclose(self):
            self.closed = True

    upstream = LiveStream()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=upstream))
    async with httpx.AsyncClient(transport=transport) as client:
        result = await ADAPTERS[OPENAI_CHAT].forward(client, TARGET, alias_name="public", payload={"stream": True})
        assert (await anext(result.stream)).text == "hello"
        await result.stream.aclose()
    assert upstream.closed


@pytest.mark.parametrize("operation", list(ADAPTERS))
@pytest.mark.parametrize("stream", [False, True])
async def test_large_http_error_read_stops_and_preserves_retry_after(operation, stream):
    class OversizedError(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b"x" * 65536
            raise AssertionError("reading beyond the diagnostics budget")

        async def aclose(self):
            self.closed = True

    body = OversizedError()

    def reply(request):
        return httpx.Response(429, headers={"Retry-After": "7"}, stream=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        with pytest.raises(httpx.HTTPStatusError) as raised:
            await ADAPTERS[operation].forward(client, TARGET, alias_name="public", payload={"stream": stream})
    response = raised.value.response
    assert body.closed and response.status_code == 429
    assert response.headers["retry-after"] == "7" and response.content == b"x" * 16384


async def test_rejected_request_with_broken_error_body_keeps_original_status():
    class BrokenBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"bad input"
            raise httpx.ReadError("truncated")

    transport = httpx.MockTransport(lambda request: httpx.Response(400, stream=BrokenBody()))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(httpx.HTTPStatusError) as raised:
            await ADAPTERS[OPENAI_CHAT].forward(client, TARGET, alias_name="public", payload={})
    assert raised.value.response.status_code == 400 and raised.value.response.content == b"bad input"
