"""ASGI 发送取消时，先关闭流并结算，才执行预扣兜底。"""

import asyncio
from decimal import Decimal
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse

from llmpod.apps.proxyserver.inference_handler import _attach_stream_close
from llmpod.apps.proxyserver import inference_handler as handler
from llmpod.apps.proxyserver.billing import HeldReservation
from llmpod.apps.proxyserver.limits import ReservedUsage
from llmpod.apps.proxyserver.protocol.base import ForwardResult, StreamEvent, eager_stream
from llmpod.apps.proxyserver.snapshot import RouteEntry
from llmpod.config.operations import OPENAI_CHAT


class Hold:
    def __init__(self, events):
        self.events = events

    async def close(self, **_kw):
        self.events.append("hold-close")


class Reserve:
    def __init__(self, events):
        self.events = events

    async def release(self, _redis):
        self.events.append("reserve-release")


async def _run_response(response, asgi_version="2.4"):
    sent = 0

    async def receive():
        await asyncio.Future()

    async def send(message):
        nonlocal sent
        if message["type"] == "http.response.body" and message.get("body"):
            sent += 1
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await response(
            {"type": "http", "asgi": {"version": "3.0", "spec_version": asgi_version}, "method": "GET", "path": "/"},
            receive,
            send,
        )
    assert sent == 1


async def test_ablation_send_cancel_skips_generator_finally_without_close_hook():
    events = []

    async def body():
        try:
            yield b"generated-output"
        finally:
            events.append("settled")

    response = StreamingResponse(body())
    await _run_response(response)
    assert events == []  # 控制组：ASGI 取消不自动执行生成器 finally
    await response.body_iterator.aclose()


@pytest.mark.parametrize("asgi_version", ["2.3", "2.4"])
async def test_cancel_closes_iterator_before_release(asgi_version):
    events = []

    async def body():
        try:
            yield b"generated-output"
        finally:
            events.append("settled")

    response = handler._StreamCloseGuard(body())
    exited = {"exited": True}
    _attach_stream_close(response, Hold(events), Reserve(events), object(), "chat", "r1", exited)
    await _run_response(response, asgi_version)
    assert events == ["settled", "hold-close", "reserve-release"]


async def test_repeated_cancel_waits_for_stream_settlement_and_release():
    closing, resume = asyncio.Event(), asyncio.Event()
    events = []

    async def body():
        try:
            yield b"generated-output"
        finally:
            closing.set()
            await resume.wait()
            events.append("settled")

    response = handler._StreamCloseGuard(body())
    _attach_stream_close(response, Hold(events), Reserve(events), object(), "chat", "r1", {"exited": True})
    task = asyncio.create_task(_run_response(response))
    try:
        await asyncio.wait_for(closing.wait(), 1)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done() and not events
    finally:
        resume.set()
        await asyncio.wait_for(task, 1)
    assert events == ["settled", "hold-close", "reserve-release"]


async def test_first_frame_sent_before_reentering_queue_and_background_runs_once():
    events = []

    async def receive():
        await asyncio.Future()

    async def send(message):
        if message.get("body"):
            events.append(message["body"])

    async def body():
        yield b"first"
        await asyncio.sleep(0)
        yield b"second"

    async def background():
        events.append("background")

    response = handler._StreamCloseGuard(body(), background=BackgroundTask(background))
    asyncio.get_running_loop().call_soon(events.append, "queued")
    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    assert events == [b"first", "queued", b"second", "background"]


@pytest.mark.parametrize("failure", ["disconnect", "send", "receive"])
async def test_header_interruption_closes_eager_stream_without_consuming_body(monkeypatch, failure):
    events = []

    async def upstream():
        try:
            yield StreamEvent(wire=b"first")
            pytest.fail("unexpected second read")
        finally:
            events.append("upstream-closed")

    async def receive():
        if failure == "receive":
            raise ValueError("receive")
        return {"type": "http.disconnect"}

    async def send(message):
        assert message["type"] == "http.response.start"
        if failure == "send":
            raise ValueError("send")
        await asyncio.Future()

    monkeypatch.setattr(handler.proxy_metrics, "exit_request", lambda: events.append("exit"))
    result = await eager_stream(upstream())
    response = await handler.respond(
        runtime=None,
        redis=None,
        ctx=None,
        entry=None,
        held=None,
        reserved=None,
        target=None,
        adapter=None,
        result=result,
        body={},
        operation=OPENAI_CHAT,
        request_id="r1",
        start=time.monotonic(),
        retry_count=0,
        route_reason="weighted",
    )
    _attach_stream_close(
        response,
        Hold(events),
        Reserve(events),
        object(),
        "chat",
        "r1",
        response.stream_exited,
        on_exit=lambda: events.append("unregistered"),
    )
    call = response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    if failure == "disconnect":
        await asyncio.wait_for(call, 2)
    else:
        with pytest.raises(ValueError, match=failure):
            await asyncio.wait_for(call, 2)
    assert events == ["upstream-closed", "hold-close", "reserve-release", "exit", "unregistered"]


async def test_eager_stream_close_reaches_upstream_generator():
    closed = []

    async def upstream():
        try:
            yield StreamEvent(wire=b"first")
            await asyncio.Future()
        finally:
            closed.append(True)

    result = await eager_stream(upstream())
    assert (await anext(result.stream)).wire == b"first"
    await result.stream.aclose()
    assert closed == [True]


@pytest.mark.parametrize(
    ("asgi_version", "disconnect_at", "direct_cancel"),
    [
        ("2.3", "body", False),
        ("2.3", "close", False),
        ("2.3", "usage", False),
        ("2.3", "billing", False),
        ("2.3", "eof", False),
        ("2.4", "body", False),
        ("2.3", "close", True),
        ("2.3", "usage", True),
        ("2.3", "billing", True),
        ("2.4", "close", True),
        ("2.4", "billing", True),
    ],
)
async def test_disconnect_finishes_settlement_and_logs_once(monkeypatch, asgi_version, disconnect_at, direct_cancel):
    """真实 ASGI 取消覆盖整个收尾：已交付内容收费一次、释放预占、写一条日志。"""
    reached, resume, never = asyncio.Event(), asyncio.Event(), asyncio.Event()
    events, records, usage_calls = [], [], []
    usage = {"prompt_tokens": 32, "completion_tokens": 8, "total_tokens": 40}

    async def checkpoint(phase):
        if disconnect_at == phase:
            reached.set()
            await resume.wait()
        await asyncio.sleep(0)

    class Upstream:
        def __init__(self):
            self.frames = iter(
                [
                    StreamEvent(wire=b"data: content\n\n", usage=usage, text="model output", finish_reason="stop"),
                    StreamEvent(wire=b"data: [DONE]\n\n"),
                ]
            )
            self.started = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.started and disconnect_at == "body":
                await never.wait()
            self.started = True
            frame = next(self.frames, None)
            if frame is None:
                raise StopAsyncIteration
            return frame

        async def aclose(self):
            await checkpoint("close")
            events.append("upstream-closed")

    async def receive():
        if direct_cancel:
            await never.wait()
        await reached.wait()
        events.append("disconnect")
        resume.set()
        return {"type": "http.disconnect"}

    async def send(message):
        if disconnect_at == "body" and message.get("body"):
            if asgi_version == "2.4":
                raise asyncio.CancelledError
            reached.set()

    counter = {"reserved": 100}

    async def incrby(key, amount):
        counter[key] += amount

    redis = SimpleNamespace(incrby=incrby)
    reserved = ReservedUsage(request_id="disconnect-test")
    reserved.add("reserved", 100)

    async def settle_usage(_redis, _ctx, _name, actual, reserve):
        await checkpoint("usage")
        await reserve.settle(_redis)
        usage_calls.append(actual)

    async def bill(*_args, **_kwargs):
        await checkpoint("billing")
        events.append("billed")

    billing = SimpleNamespace(settle=AsyncMock(side_effect=bill), release=AsyncMock())
    ctx = SimpleNamespace(key_id=1, tenant_id=2)
    entry = RouteEntry(1, "m1", "published", Decimal("2"), Decimal("4"))
    held = HeldReservation(billing, ctx, entry, Decimal("0.01"))
    metrics = SimpleNamespace(
        record_ttft=lambda *a, **k: None,
        outcome_labels=lambda *a: {},
        exit_request=lambda: events.append("exit"),
        record_outcome=lambda *a, **k: events.append("outcome"),
    )
    monkeypatch.setattr(handler, "settle_usage", settle_usage)
    monkeypatch.setattr(handler, "proxy_metrics", metrics)
    monkeypatch.setattr(handler, "_note_endpoint_success", lambda *a: None)
    monkeypatch.setattr(handler, "build_record", lambda *a, **kwargs: kwargs)
    monkeypatch.setattr(handler, "spawn_log", lambda _runtime, record: records.append(record))
    response = await handler.respond(
        SimpleNamespace(),
        redis,
        ctx,
        entry,
        held,
        reserved,
        SimpleNamespace(endpoint_id=10, served_model="internal"),
        # 桩适配器按 OPENAI_CHAT 真实语义声明：有 [DONE] 哨兵，不需要终态事件
        SimpleNamespace(protocol="openai", records_logs=True, requires_terminal_event=False),
        ForwardResult(stream=Upstream()),
        {"model": "m1"},
        OPENAI_CHAT,
        "disconnect-test",
        time.monotonic(),
        retry_count=0,
        route_reason="weighted",
    )
    _attach_stream_close(response, held, reserved, redis, OPENAI_CHAT, "disconnect-test", response.stream_exited)
    call = response({"type": "http", "asgi": {"spec_version": asgi_version}}, receive, send)
    if direct_cancel:
        # 服务停止时可能直接取消 ASGI 任务，独立于客户端断连触发的 AnyIO 取消。
        task = asyncio.create_task(call)
        try:
            await asyncio.wait_for(reached.wait(), timeout=2)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
    elif asgi_version == "2.4":
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(call, timeout=2)
    else:
        await asyncio.wait_for(call, timeout=2)

    assert events.count("upstream-closed") == 1
    assert events.count("billed") == 1
    assert events.count("exit") == 1 and events.count("outcome") == 1
    assert usage_calls == [usage]
    assert counter["reserved"] == 0
    billing.settle.assert_awaited_once()
    assert billing.settle.call_args.args[2] == Decimal("0.000096")
    billing.release.assert_not_awaited()
    assert len(records) == 1 and records[0]["usage"] == usage
    assert records[0]["status"] == ("interrupted" if disconnect_at == "body" else "success")
