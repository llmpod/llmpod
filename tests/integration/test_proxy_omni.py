"""Omni 多模态路由契约集成测试（stub 驱动：FakeSession 配置态 + MockTransport 协议桩）。

覆盖：multipart 入站解析（转写）、二进制出站透传（speech 音频 + 计量头）、
镜像事件开关（默认关，settings 打开后在透传事件之外追加官方形状镜像事件）、
images 按实际交付结算、voices 三端点的归属隔离（list/create/delete 的 Key 过滤
与换名转发）。

事件帧与响应形状取自 2026-12-09 上游源码核对（vLLM transcription chunk 形状、
omni speech 计量头、images b64 响应）。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from _fakes import FakeRedis, ProxySession

import llmpod.apps.proxyserver.routes.inference as app_mod
from llmpod.apps.proxyserver.app import create_proxy_app
from llmpod.config.operations import (
    OPENAI_AUDIO_SPEECH,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_AUDIO_TRANSLATIONS,
    OPENAI_CHAT,
    OPENAI_IMAGES_EDITS,
    OPENAI_IMAGES_GENERATIONS,
)
from llmpod.models import ApiKey, ModelEndpoint, RequestLog, Route, RouteBinding


def _hash(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()


def _seeded_db(operations: list[str]) -> ProxySession:
    """配置态：路由 m1(published, 1 端点承接所测面) + Key sk-live123。"""
    db = ProxySession()
    now = datetime(2024, 1, 1, tzinfo=timezone.utc)
    db.preload(
        Route(
            id=1,
            name="m1",
            status="published",
            input_price_per_mtok=None,
            output_price_per_mtok=None,
            failover_enabled=False,
            failover_max_retries=0,
            created_at=now,
            updated_at=now,
        )
    )
    db.preload(
        ModelEndpoint(
            id=10,
            deployment_id="dep-1",
            model_deployment_replica_id="replica-10",
            instance_id=None,
            engine_type="vllm",
            protocol="openai",
            api_base="http://engine.test",
            path=None,
            api_key=None,
            served_model="internal-m1",
            name="m1",
            context_window=None,
            operations=operations,
            capabilities=[],
            enabled=True,
            health_status="healthy",
            created_at=now,
            updated_at=now,
        )
    )
    db.preload(
        RouteBinding(
            id=1,
            route_id=1,
            endpoint_id=10,
            weight=1,
            priority=0,
            enabled=True,
            created_at=now,
            updated_at=now,
        )
    )
    db.preload(
        ApiKey(
            id=1,
            key_hash=_hash("sk-live123"),
            tenant_id=None,
            name="k",
            allowed_models=["m1"],
            rpm_limit=None,
            tpm_limit=None,
            total_token_quota=None,
            model_token_quotas={},
            status="active",
            expires_at=None,
            created_at=now,
            updated_at=now,
        )
    )
    return db


async def _proxy_app_client(operations: list[str]):
    from llmpod.apps.proxyserver.voice import invalidate_voice_cache

    app = create_proxy_app()
    db = _seeded_db(operations)
    redis = FakeRedis()

    async def _db_gen():
        yield db

    async def _redis_gen():
        yield redis

    from llmpod.db import get_db
    from llmpod.apps.proxyserver.routes.inference import inference_db, inference_redis

    app.dependency_overrides[get_db] = _db_gen
    app.dependency_overrides[inference_db] = _db_gen
    app.dependency_overrides[inference_redis] = _redis_gen

    # 音色解析缓存是进程级：用例的 FakeSession 各自独立，进场清、退场清，
    # 互不渗透
    invalidate_voice_cache()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c, db, redis, app
    finally:
        invalidate_voice_cache()
    app.dependency_overrides.clear()


AUTH = {"Authorization": "Bearer sk-live123"}


def _maintenance_stub(enabled: bool, message: str = "系统维护中"):
    """维护态桩（snapshot.get_maintenance 的替身，同 test_proxy_maintenance 口径）。"""
    from llmpod.services.settings_service import MaintenanceState

    async def _stub(db):
        return MaintenanceState(enabled=enabled, message=message)

    return _stub


def _attach_logger(app, db, tmp_path):
    from llmpod.apps.proxyserver.bodystore import LocalFileBodyStore
    from llmpod.apps.proxyserver.request_logger import RequestLogger

    app.state.proxy.logger = RequestLogger(
        db_factory=None,
        store=LocalFileBodyStore(root=tmp_path),
        snapshot_enabled=lambda: True,
    )
    app.state.proxy.log_db = db


@pytest.mark.parametrize("face", ["transcriptions", "translations"])
@pytest.mark.parametrize(
    ("key_name", "engine", "local", "stream", "expected_format"),
    [
        ("control-plane-proxy", "vllm", True, True, "json"),
        ("control-plane-proxy", "vllm", True, False, "verbose_json"),
        ("regular", "vllm", True, True, "verbose_json"),
        ("control-plane-proxy", "sglang", True, True, "verbose_json"),
        ("control-plane-proxy", "vllm", False, True, "verbose_json"),
    ],
)
async def test_debug_stt_stream_format(monkeypatch, face, key_name, engine, local, stream, expected_format):
    def handler(request):
        assert request.url.path == f"/v1/audio/{face}"
        assert f'name="response_format"\r\n\r\n{expected_format}\r\n'.encode() in request.content
        assert b'name="prompt"\r\n\r\n1\r\n' in request.content
        assert (b"timestamp_granularities[]" in request.content) == (expected_format == "verbose_json")
        if stream:
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n',
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(200, json={"text": "hello", "duration": 1.2, "segments": []})

    async for c, db, _, _ in _proxy_app_client([OPENAI_AUDIO_TRANSCRIPTIONS, OPENAI_AUDIO_TRANSLATIONS]):
        db.all(ApiKey)[0].name = key_name
        db.all(ModelEndpoint)[0].engine_type = engine
        if not local:
            db.all(ModelEndpoint)[0].deployment_id = None
        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
            resp = await c.post(
                f"/v1/audio/{face}",
                data={
                    "model": "m1",
                    "stream": str(stream).lower(),
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "segment",
                    "prompt": "1",
                },
                files={"file": ("clip.mp3", b"test", "audio/mpeg")},
                headers=AUTH,
            )
        assert resp.status_code == 200
        assert "hello" in resp.text
        assert ("[DONE]" in resp.text) == stream


@pytest.fixture
async def billed_audio(tmp_path):
    from unittest.mock import AsyncMock, Mock
    from llmpod.apps.proxyserver.billing import HeldReservation

    operations = [OPENAI_AUDIO_TRANSCRIPTIONS, OPENAI_AUDIO_TRANSLATIONS, OPENAI_AUDIO_SPEECH]
    async for c, db, redis, app in _proxy_app_client(operations):
        _attach_logger(app, db, tmp_path)
        route = db.all(Route)[0]
        route.stt_price_per_second = Decimal("0.25")
        route.input_price_per_mtok = route.output_price_per_mtok = Decimal("1000")
        held = Mock(spec=HeldReservation)
        app.state.proxy.billing = AsyncMock()
        app.state.proxy.billing.hold.return_value = held
        yield c, db, redis, app, held


@pytest.mark.parametrize("local", [True, False])
async def test_stt_rounded_json_duration_keeps_original_usage(monkeypatch, billed_audio, local):
    import io
    import wave

    c, db, _, app, held = billed_audio
    if not local:
        db.all(ModelEndpoint)[0].deployment_id = None
    result = {"text": "hello", "usage": {"type": "duration", "seconds": 1}}
    # WAV 实际只有半秒，vLLM 的普通 JSON 向上取整为 1 秒。
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(bytes(16000))
    async with AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))) as upstream:
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1"},
            files={"file": ("a.wav", audio.getvalue(), "audio/wav")},
            headers=AUTH,
        )
    assert resp.json() == result
    await asyncio.gather(*app.state.proxy.log_tasks)
    (row,) = db.all(RequestLog)
    assert row.upstream_usage == result["usage"]
    assert row.usage_source == ("media" if local else "upstream")
    assert row.stt_seconds == (Decimal("0.5") if local else Decimal(1))
    assert row.cost == held.settle.await_args.args[0] == row.stt_seconds * Decimal("0.25")


@pytest.mark.parametrize("face", ["transcriptions", "translations"])
@pytest.mark.parametrize("local", [True, False])
async def test_vllm_stt_text_keeps_usage(monkeypatch, billed_audio, face, local):
    c, db, _, app, held = billed_audio
    if not local:
        db.all(ModelEndpoint)[0].deployment_id = None
    result = {"text": "你好，世界", "usage": {"type": "duration", "seconds": 3}}
    async with AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))) as upstream:
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
        resp = await c.post(
            f"/v1/audio/{face}",
            data={"model": "m1", "response_format": "text"},
            files={"file": ("clip.mp3", b"test", "audio/mpeg")},
            headers=AUTH,
        )
    assert resp.status_code == 200
    if local:
        assert resp.headers["content-type"].startswith("text/plain")
        assert resp.text == result["text"]
    else:
        assert resp.json() == result
    await asyncio.gather(*app.state.proxy.log_tasks)
    assert db.all(RequestLog)[0].stt_seconds == 3
    assert held.settle.await_args.args[0] == Decimal("0.75")


@pytest.mark.parametrize("face", ["transcriptions", "translations"])
@pytest.mark.parametrize("local", [True, False])
async def test_vllm_stt_text_plain_json_envelope_extracts_text_and_keeps_usage(monkeypatch, billed_audio, face, local):
    """纯文本 Content-Type 下误发 JSON 信封：按 text 响应解包并保留上游用量。"""
    c, db, _, app, held = billed_audio
    if not local:
        db.all(ModelEndpoint)[0].deployment_id = None
    result = {"text": "你好，世界", "usage": {"type": "duration", "seconds": 3}}
    async with AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=json.dumps(result).encode(), headers={"content-type": "text/plain"})
        )
    ) as upstream:
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
        resp = await c.post(
            f"/v1/audio/{face}",
            data={"model": "m1", "response_format": "text"},
            files={"file": ("clip.mp3", b"test", "audio/mpeg")},
            headers=AUTH,
        )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    if local:
        assert resp.text == result["text"]
    else:
        assert resp.text == json.dumps(result)
    await asyncio.gather(*app.state.proxy.log_tasks)
    assert db.all(RequestLog)[0].stt_seconds == (3 if local else None)
    if local:
        assert held.settle.await_args.args[0] == Decimal("0.75")


@pytest.mark.parametrize("face", ["transcriptions", "translations"])
@pytest.mark.parametrize(
    ("wire", "expected_status", "seconds"),
    [
        ("{}", "error", None),
        ('{"usage":{"seconds":5}}', "error", None),
        ('{"text":null}', "error", None),
        ("", "error", None),
        ('data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n', "interrupted", None),
        ('data: {"usage":{"seconds":5}}\n\ndata: [DONE]\n\n', "interrupted", None),
        ('data: {"type":"transcript.text.delta","delta":"partial"}\n\n', "interrupted", None),
        ('data: {"type":"transcript.text.delta","delta":"hi","usage":{"seconds":0.5}}\n\n', "interrupted", 0.5),
        ('{"text":""}', "success", 1),
        ('data: {"type":"transcript.text.done","text":""}\n\n', "success", 1),
        ('data: {"choices":[{"delta":{"content":""},"finish_reason":"stop"}]}\n\n', "success", 1),
        ('data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n', "success", 1),
    ],
)
async def test_transcription_result_billing(monkeypatch, billed_audio, face, wire, expected_status, seconds):
    from llmpod.apps.webserver.services.endpoint_probe import _probe_wav
    from llmpod.config.settings import settings

    monkeypatch.setattr(settings, "stt_stream_mirror_enabled", True)
    stream = wire.startswith("data:")
    mime = "text/event-stream" if stream else ("application/json" if wire else "text/plain")

    def handler(request):
        return httpx.Response(200, content=wire.encode(), headers={"content-type": mime})

    c, db, _, app, held = billed_audio
    async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
        resp = await c.post(
            f"/v1/audio/{face}",
            data={"model": "m1", "stream": str(stream).lower()},
            files={"file": ("a.wav", _probe_wav(), "audio/wav")},
            headers=AUTH,
        )
    await asyncio.gather(*app.state.proxy.log_tasks)
    (row,) = db.all(RequestLog)
    assert row.status == expected_status
    assert app.state.proxy.billing.hold.await_args.args[2] == Decimal("0.25")
    if expected_status == "error":
        assert resp.status_code == 502
        held.release.assert_awaited_once()
        held.settle.assert_not_awaited()
    else:
        assert resp.status_code == 200
        held.settle.assert_awaited_once()
        assert held.settle.await_args.args[0] == row.cost
    assert row.stt_seconds == seconds
    assert row.cost == (Decimal("0.25") * Decimal(seconds) if seconds is not None else None)
    if expected_status != "success":
        assert "transcript.text.done" not in resp.text and "[DONE]" not in resp.text


@pytest.mark.parametrize("face", ["transcriptions", "translations"])
@pytest.mark.parametrize("response_format", ["json", "text"])
@pytest.mark.parametrize(
    "content", [" \n", '{"detail":"service unavailable"}', '{"success":false}', '{"message":"failed"}']
)
async def test_invalid_text_response_does_not_bill_media(monkeypatch, billed_audio, face, response_format, content):
    from llmpod.apps.webserver.services.endpoint_probe import _probe_wav

    c, db, _, app, held = billed_audio
    async with AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=content))) as upstream:
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
        resp = await c.post(
            f"/v1/audio/{face}",
            data={"model": "m1", "response_format": response_format},
            files={"file": ("sample.wav", _probe_wav(), "audio/wav")},
            headers=AUTH,
        )
    await asyncio.gather(*app.state.proxy.log_tasks)
    assert resp.status_code == 502 and db.all(RequestLog)[0].cost is None
    held.release.assert_awaited_once()
    held.settle.assert_not_awaited()


@pytest.mark.parametrize("stream_format", [None, "audio"])
@pytest.mark.parametrize(
    ("mime", "content"),
    [
        ("audio/wav", b""),
        ("audio/wav", b'{"error":{"message":"failed"}}'),
        ("audio/wav", b'{"detail":"service unavailable"}'),
        ("application/octet-stream", b'{"success":false}'),
        (None, b'{"message":"failed"}'),
        (None, b'{"error":{"message":"failed"}}'),
        ("application/json", b'{"error":{"message":"failed"}}'),
        ("application/problem+json", b'{"detail":"failed"}'),
        ("text/plain", b"service unavailable"),
    ],
)
async def test_invalid_speech_releases_hold(monkeypatch, billed_audio, stream_format, mime, content):
    def handler(request):
        return httpx.Response(200, content=content, headers={"content-type": mime} if mime else {})

    c, db, _, app, held = billed_audio
    body = {"model": "m1", "input": "hello", "voice": "alloy"}
    if stream_format:
        body["stream_format"] = stream_format
    async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
        resp = await c.post("/v1/audio/speech", json=body, headers=AUTH)
    await asyncio.gather(*app.state.proxy.log_tasks)
    (row,) = db.all(RequestLog)
    assert resp.status_code == 502
    assert row.status == "error" and row.cost is None and not row.usage_estimated
    held.release.assert_awaited_once()
    held.settle.assert_not_awaited()


@pytest.mark.parametrize("error", [False, True])
async def test_raw_speech_without_content_type(monkeypatch, billed_audio, error):
    async def chunks():
        yield b"{"
        if error:
            yield b'"error":{"message":"failed"}'
            yield b"}"
        else:
            yield b"\x00\x01"

    def handler(request):
        return httpx.Response(200, content=chunks())

    c, db, _, app, held = billed_audio
    async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "alloy", "stream_format": "audio"},
            headers=AUTH,
        )
    await asyncio.gather(*app.state.proxy.log_tasks)
    (row,) = db.all(RequestLog)
    if error:
        assert resp.status_code == 502 and row.cost is None
        held.release.assert_awaited_once()
        held.settle.assert_not_awaited()
    else:
        assert resp.status_code == 200 and resp.content == b"{\x00\x01"
        assert resp.headers["content-type"] == "application/octet-stream"
        assert row.usage_estimated and row.cost > 0
        assert held.settle.await_args.args[0] == row.cost


@pytest.mark.parametrize("size", [10, 9000])
async def test_raw_speech_error_split_after_whitespace(monkeypatch, billed_audio, size):
    async def chunks():
        yield b" \n"
        yield b'{"detail":'
        yield b'"' + b"x" * size
        yield b'"}'

    c, db, _, app, held = billed_audio
    async with AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=chunks()))) as upstream:
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
        resp = await c.post(
            "/v1/audio/speech", json={"model": "m1", "input": "hello", "stream_format": "audio"}, headers=AUTH
        )
    await asyncio.gather(*app.state.proxy.log_tasks)
    assert resp.status_code == 502 and db.all(RequestLog)[0].cost is None
    held.release.assert_awaited_once()
    held.settle.assert_not_awaited()


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("truncated", [True, False])
async def test_speech_wav_needs_samples(monkeypatch, billed_audio, stream, truncated):
    from llmpod.apps.webserver.services.endpoint_probe import _probe_wav

    wav = _probe_wav()

    async def chunks():
        yield wav[:2]
        yield wav[2:44]
        if not truncated:
            yield wav[44:]

    c, db, _, app, held = billed_audio
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, content=chunks(), headers={"content-type": "audio/wav"})
    )
    body = {"model": "m1", "input": "hello"}
    if stream:
        body["stream_format"] = "audio"
    async with AsyncClient(transport=transport) as upstream:
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
        resp = await c.post("/v1/audio/speech", json=body, headers=AUTH)
    await asyncio.gather(*app.state.proxy.log_tasks)
    if truncated:
        assert resp.status_code == 502 and db.all(RequestLog)[0].cost is None
        held.release.assert_awaited_once()
        held.settle.assert_not_awaited()
    else:
        assert resp.status_code == 200 and resp.content == wav
        held.settle.assert_awaited_once()


@pytest.mark.parametrize("voice", ["alloy", "voice_missing"])
async def test_speech_releases_read_connection_before_billing_and_forward(monkeypatch, billed_audio, voice):
    c, db, _, app, held = billed_audio
    reading = False
    execute, rollback = db.execute, db.rollback

    async def read(stmt):
        nonlocal reading
        reading = True
        return await execute(stmt)

    async def end_reads():
        nonlocal reading
        reading = False
        await rollback()

    monkeypatch.setattr(db, "execute", read)
    monkeypatch.setattr(db, "rollback", end_reads)
    observed = []
    app.state.proxy.billing.hold.side_effect = lambda *_a, **_kw: observed.append(("hold", reading)) or held
    held.release.side_effect = lambda *_a, **_kw: observed.append(("release", reading))
    held.settle.side_effect = lambda *_a, **_kw: observed.append(("settle", reading))

    def handler(request):
        observed.append(("forward", reading))
        return httpx.Response(200, content=b"audio", headers={"content-type": "audio/pcm"})

    async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
        resp = await c.post("/v1/audio/speech", json={"model": "m1", "input": "hi", "voice": voice}, headers=AUTH)
    await asyncio.gather(*app.state.proxy.log_tasks)
    if voice == "voice_missing":
        assert resp.status_code == 404
        assert observed == [("hold", False), ("release", False)]
    else:
        assert resp.status_code == 200
        assert observed[:3] == [("hold", False), ("forward", False), ("settle", False)]


@pytest.mark.parametrize(
    ("wire", "expected_cost"),
    [
        ('data: {"type":"error","message":"failed"}\n\n', None),
        ('data: {"error":{"message":"failed"}}\n\n', None),
        ("event: error\ndata: failed\n\n", None),
        ("data: [DONE]\n\n", None),
        ('data: {"type":"speech.audio.delta","audio":"??"}\n\n', None),
        ('data: {"type":"speech.audio.done","usage":{"input_tokens":5,"output_tokens":7}}\n\n', None),
        ('data: {"type":"speech.audio.delta","audio":""}\n\n', None),
        (
            'data: {"type":"speech.audio.delta","audio":"AQI="}\n\n'
            'data: {"type":"speech.audio.done","usage":{"input_tokens":5,"output_tokens":7}}\n\n',
            Decimal("0.012"),
        ),
    ],
)
async def test_speech_sse_only_bills_audio(monkeypatch, billed_audio, wire, expected_cost):
    def handler(request):
        return httpx.Response(200, text=wire, headers={"content-type": "text/event-stream"})

    c, db, redis, app, held = billed_audio
    async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "alloy", "stream_format": "sse"},
            headers=AUTH,
        )
    await asyncio.gather(*app.state.proxy.log_tasks)
    (row,) = db.all(RequestLog)
    assert row.cost == expected_cost
    if expected_cost is None:
        assert row.status == "error" and not row.usage_estimated
        assert not int(redis.store.get("llmpod:quota:key:1", 0))
    else:
        assert row.status == "success" and "AQI=" in resp.text
    if "failed" in wire:
        assert resp.status_code == 200 and "failed" in resp.text
    if resp.status_code == 502:
        held.release.assert_awaited_once()
        held.settle.assert_not_awaited()
    else:
        assert resp.status_code == 200
        held.settle.assert_awaited_once()
        assert held.settle.await_args.args[0] == expected_cost


# ── transcriptions（multipart 入站 + 镜像开关）──────────────────────────────


def _transcription_upstream(stream: bool = False):
    """mock 上游：非流式 json 带 usage（时长口径）；流式发 chat 式 chunk。"""

    def handler(request: httpx.Request) -> httpx.Response:
        # 精确路径断言（非子串）：face_url 侧已补版本根，适配器再带 /v1 会双拼
        assert str(request.url) == "http://engine.test/v1/audio/transcriptions"
        assert request.headers["content-type"].startswith("multipart/form-data")
        # multipart 转发保留了文件件与字段（model 已换内部名）
        body = request.content
        assert b"internal-m1" in body
        assert b"file" in body
        if not stream:
            return httpx.Response(
                200,
                json={"text": "hello world", "usage": {"type": "duration", "seconds": 12.5}},
            )
        frames = [
            {
                "id": "trsc-1",
                "object": "transcription.chunk",
                "model": "internal-m1",
                "choices": [{"index": 0, "delta": {"content": "hello "}, "finish_reason": None}],
            },
            {
                "id": "trsc-1",
                "object": "transcription.chunk",
                "model": "internal-m1",
                "choices": [{"index": 0, "delta": {"content": "world"}, "finish_reason": None}],
            },
        ]
        wire = b"".join(f"data: {json.dumps(e)}\n\n".encode() for e in frames) + b"data: [DONE]\n\n"
        return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

    return handler


class TestTranscriptions:
    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_AUDIO_TRANSCRIPTIONS]):
            yield value

    @pytest.mark.parametrize("face", ["transcriptions", "translations"])
    async def test_rejects_missing_or_duplicate_audio_file(self, client, monkeypatch, face):
        c, *_ = client
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: pytest.fail("unexpected upstream request"))
        audio = ("file", ("a.wav", b"sample", "audio/wav"))
        for files in ([audio, audio], [("other", audio[1])], [("file", (None, "text")), audio]):
            resp = await c.post(f"/v1/audio/{face}", data={"model": "m1"}, files=files, headers=AUTH)
            assert resp.status_code == 400
            assert resp.json()["error"]["code"] == "invalid_file"
            assert resp.headers["x-request-id"]

    @pytest.mark.parametrize("face", ["transcriptions", "translations"])
    @pytest.mark.parametrize(
        "frame",
        [
            'data: {"error":{"message":"failed"}}',
            'data: {"type":"error","message":"failed"}',
            'data: {"usage":{"seconds":1}}\n\ndata: {"error":{"message":"failed"}}',
            'data: {"choices":[{"delta":{"content":"part"}}]}\n\ndata: {"object":"error","message":"failed"}',
            "event: error\ndata: failed",
        ],
    )
    async def test_stream_error_never_bills_uploaded_duration(self, client, monkeypatch, tmp_path, face, frame):
        import io
        import wave
        from unittest.mock import AsyncMock, Mock
        from llmpod.config.settings import settings
        from llmpod.apps.proxyserver.billing import HeldReservation

        c, db, _, app = client
        _attach_logger(app, db, tmp_path)
        db.all(ModelEndpoint)[0].operations = [OPENAI_AUDIO_TRANSCRIPTIONS, OPENAI_AUDIO_TRANSLATIONS]
        db.all(Route)[0].stt_price_per_second = Decimal("0.25")
        monkeypatch.setattr(settings, "stt_stream_mirror_enabled", True)
        held = Mock(spec=HeldReservation)
        app.state.proxy.billing = AsyncMock()
        app.state.proxy.billing.hold.return_value = held
        sample = io.BytesIO()
        with wave.open(sample, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            wav.writeframes(bytes(16000))

        def handler(request):
            return httpx.Response(
                200, text=frame + "\n\ndata: [DONE]\n\n", headers={"content-type": "text/event-stream"}
            )

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
            resp = await c.post(
                f"/v1/audio/{face}",
                data={"model": "m1", "stream": "true"},
                files={"file": ("a.wav", sample.getvalue(), "audio/wav")},
                headers=AUTH,
            )
        assert "failed" in resp.text and "transcript.text.done" not in resp.text
        await asyncio.gather(*app.state.proxy.log_tasks)
        (row,) = db.all(RequestLog)
        assert row.status == "error" and row.cost is None and row.stt_seconds is None
        assert app.state.proxy.billing.hold.await_args.args[2] == Decimal("0.25")
        held.settle.assert_awaited_once()
        assert held.settle.await_args.args[0] is None

    @pytest.mark.parametrize("stream", [False, True])
    async def test_error_envelope_or_empty_stream_is_not_a_success(self, client, monkeypatch, stream):
        c, *_ = client

        def handler(request):
            if stream:
                return httpx.Response(200, text="data: [DONE]\n\n")
            return httpx.Response(200, json={"error": {"message": "failed"}})

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *_: upstream)
            resp = await c.post(
                "/v1/audio/transcriptions",
                data={"model": "m1", "stream": str(stream).lower()},
                files={"file": ("a.wav", b"audio", "audio/wav")},
                headers=AUTH,
            )
        assert resp.status_code == 502

    async def test_route_contract_401_404(self, client):
        c, *_ = client
        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1"},
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers={"Authorization": "Bearer nope"},
        )
        assert resp.status_code == 401
        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "nope"},
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 404

    async def test_missing_model_400(self, client):
        c, *_ = client
        resp = await c.post(
            "/v1/audio/transcriptions",
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "missing_model"

    async def test_duplicate_scalar_fields_last_value_wins(self, client):
        """标量字段重复出现：后值覆盖（不聚合成 list）。

        修复前 model/name 重复会聚合成 list：路由解析 `routes.get(list)` 抛
        TypeError、音色注册 `.strip()` 抛 AttributeError，都打穿成未鉴权可
        触发的 500。[] 后缀数组字段（OpenAI 惯例）仍聚合。
        """
        c, *_ = client
        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": ["m1", "nope"]},  # dict+list 展开成同名重复字段（[] 形态序列会炸 AsyncClient）
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        # 后值覆盖：model=nope → 路由解析 404（不再 500）
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "model_not_found"

    async def test_nonstream_forward_and_log(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_transcription_upstream()), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "stream": "false"},
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["text"] == "hello world"
        # 非流式转写响应无 model 字段（上游本就没有）：透传不添加
        assert "model" not in body

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.operation == "openai.audio_transcriptions"
        assert row.stt_seconds == Decimal("12.5")
        assert row.status == "success"
        assert row.prompt_tokens == 0  # 按秒口径，token 不计量

    async def test_unknown_duration_keeps_text_and_marks_missing(self, client, monkeypatch, tmp_path):
        """上游已交付但无法确定文件时长，返回正文并记录免扣原因。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.stt_price_per_second = Decimal("0.01")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"hello world", headers={"content-type": "text/plain"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "response_format": "text"},
            files={"file": ("a.wav", b"a" * 160000, "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.text == "hello world"
        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.stt_seconds is None
        assert row.usage_source == "missing"
        assert row.cost is None

    @pytest.mark.parametrize("stream", [True, False])
    @pytest.mark.parametrize("known", [True, False])
    @pytest.mark.parametrize("priced", [True, False])
    async def test_token_usage_kept_when_seconds_absent(self, client, monkeypatch, tmp_path, stream, known, priced):
        import io
        import wave

        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        if priced:
            db.all(Route)[0].stt_price_per_second = Decimal("0.01")
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            wav.writeframes(bytes(32000))
        usage = {"type": "tokens", "input_tokens": 11, "output_tokens": 4, "input_token_details": {"audio_tokens": 9}}

        def handler(request):
            event = {"text": "transcript", "usage": usage}
            if stream:
                event["type"] = "transcript.text.done"
                return httpx.Response(200, text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n")
            return httpx.Response(200, json=event)

        upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: upstream)
        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "stream": str(stream).lower()},
            files={"file": ("sample.wav", audio.getvalue() if known else b"unknown", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200 and "transcript" in resp.text
        assert "upstream_usage" not in resp.text
        await asyncio.sleep(0.05)
        (row,) = db.all(RequestLog)
        # 保留流式原有配额行为。非流式新增明细只用于对账，不改变实时和重建配额。
        assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == ((11, 4, 15) if stream else (0, 0, 0))
        assert int(redis.store.get("llmpod:quota:key:1", 0)) == (15 if stream else 0)
        assert row.upstream_usage == usage
        assert row.usage_source == ("media" if known else "missing")
        assert row.stt_seconds == (Decimal(1) if known else None)
        assert row.cost == (Decimal("0.01") if known and priced else None)

    async def test_stream_mirror_off_by_default(self, client, monkeypatch, tmp_path):
        """镜像默认关：客户端只见上游 chunk 事件，无 transcript.text.* 镜像。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_transcription_upstream(stream=True)), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "stream": "true"},
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = (await resp.aread()).decode()
        assert "transcription.chunk" in text
        assert "transcript.text.delta" not in text  # 镜像默认关
        assert text.endswith("data: [DONE]\n\n")

    async def test_stream_mirror_on_when_enabled(self, client, monkeypatch, tmp_path):
        """镜像开：chunk 原样透传 + 追加官方形状 delta/done（只增不改）。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        from llmpod.config.settings import settings

        monkeypatch.setattr(settings, "stt_stream_mirror_enabled", True)
        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_transcription_upstream(stream=True)), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "stream": "true"},
            files={"file": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        text = (await resp.aread()).decode()
        # 上游事件原样透传（model 回写别名）
        assert '"object": "transcription.chunk"' in text
        assert '"model": "m1"' in text
        # 镜像事件追加（同文本）
        assert '"type": "transcript.text.delta"' in text
        assert '"delta": "hello "' in text
        assert '"delta": "world"' in text
        # done 在 [DONE] 之前（追加不插队）
        done_pos = text.index('"type": "transcript.text.done"')
        sentinel_pos = text.rindex("data: [DONE]")
        assert done_pos < sentinel_pos

    async def test_stream_diarized_official_events_not_mirrored_and_usage_collected(
        self, client, monkeypatch, tmp_path
    ):
        """diarized 流（上游全发官方形状 transcript.text.*）：镜像开也不补重复
        done；官方形状事件带的 usage 照采（diarized 流量不再 0 秒免费）。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        from llmpod.config.settings import settings

        monkeypatch.setattr(settings, "stt_stream_mirror_enabled", True)
        db_route = db.all(Route)[0]
        db_route.stt_price_per_second = Decimal("0.01")

        def handler(request: httpx.Request) -> httpx.Response:
            frames = [
                {"type": "transcript.text.delta", "delta": "你好"},
                {"type": "transcript.text.delta", "delta": "世界"},
                {"type": "transcript.text.done", "text": "你好世界", "usage": {"type": "duration", "seconds": 25.0}},
            ]
            body = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n" for f in frames)
            return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "stream": "true"},
            files={"file": ("a.wav", b"a" * 160000, "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        text = (await resp.aread()).decode()
        # 上游自己的 done 只出现一次：镜像没补重复终态（修复前会追加一个空 done）
        assert text.count('"type": "transcript.text.done"') == 1
        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        row = rows[0]
        # 官方形状事件的 usage 被采集：25 秒 × 0.01 元/秒
        assert row.stt_seconds == Decimal("25.0")
        assert row.cost == Decimal("0.25")


# ── speech（JSON 入站 + 二进制出站 + 计量头）───────────────────────────────


def _speech_upstream_binary():
    def handler(request: httpx.Request) -> httpx.Response:
        # 精确路径断言（非子串）：防面路径再带 /v1 双拼成 /v1/v1/...
        assert str(request.url) == "http://engine.test/v1/audio/speech"
        body = json.loads(request.content)
        assert body["model"] == "internal-m1"
        assert body["voice"] == "vivian"  # 预置音色透传
        return httpx.Response(
            200,
            content=b"RIFF-fake-wav-bytes",
            headers={
                "content-type": "audio/wav",
                "x-vllm-omni-input-tokens": "42",
                "x-vllm-omni-output-tokens": "300",
                "x-vllm-omni-total-tokens": "342",
                "x-audio-truncated": "true",
            },
        )

    return handler


class TestSpeech:
    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_AUDIO_SPEECH]):
            yield value

    async def test_binary_response_passthrough_and_metering(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_speech_upstream_binary()), timeout=10)
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "你好世界", "voice": "vivian"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "audio/wav"
        assert resp.content == b"RIFF-fake-wav-bytes"  # 二进制原样
        assert resp.headers["x-audio-truncated"] == "true"

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.operation == "openai.audio_speech"
        assert row.prompt_tokens == 42  # 计量头采信
        assert row.completion_tokens == 300
        assert row.status == "success"
        assert not row.usage_estimated  # 计量头齐备不用估算
        assert row.usage_source == "upstream"
        assert row.upstream_usage == {"input_tokens": 42, "output_tokens": 300, "total_tokens": 342}

    async def test_binary_response_without_metering_headers_estimates(self, client, monkeypatch, tmp_path):
        """缺 omni 计量头（SGLang-Omni 等不发）：按请求侧输入文本估 token，不免费。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"RIFF", headers={"content-type": "audio/wav"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "你好世界测试", "voice": "vivian"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.usage_estimated is True
        assert row.usage_source == "estimated"
        assert row.upstream_usage is None
        # 6 个 CJK 字符按 1 token/字估输入段；输出段无信号记 0
        assert row.prompt_tokens == 6
        assert row.completion_tokens == 0

    async def test_speech_stream_format_counts_as_streaming(self, client):
        """stream_format=audio 即流式分档（is_streaming 钩子）：无需真实上游，
        断言鉴权失败路径不 500（分档与转发链路通畅）。"""
        c, *_ = client
        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "x", "stream_format": "audio"},
            headers={"Authorization": "Bearer nope"},
        )
        assert resp.status_code == 401

    async def test_raw_audio_stream_completes_as_success(self, client, monkeypatch, tmp_path):
        """stream_format=audio 裸流干净 EOF 记 success + stop（适配器补收尾帧）。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"RIFF-pcm-bytes", headers={"content-type": "audio/pcm"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "你好世界", "voice": "vivian", "stream_format": "audio"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.content == b"RIFF-pcm-bytes"  # 收尾空帧是纯控制帧，不产生输出字节

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "success"
        assert row.finish_reason == "stop"
        assert row.http_status == 200

    async def test_voice_reject_releases_hold(self, client, monkeypatch):
        """音色解析失败的拒绝也走退款（准入契约：预扣之后的任何拒绝都要释放）。"""
        import llmpod.apps.proxyserver.inference_handler as ih

        c, *_ = client
        original = ih._release_if_unsettled
        calls: list[dict] = []

        async def spy(held, reserved, *args, **kwargs):
            calls.append({"streaming": kwargs.get("streaming")})
            return await original(held, reserved, *args, **kwargs)

        monkeypatch.setattr(ih, "_release_if_unsettled", spy)

        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "t0k1abcdef"},
            headers=AUTH,
        )
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "voice_not_found"
        assert len(calls) == 1  # 拒绝路径触发了释放（修复前该 return 绕过内层 finally）
        assert calls[0]["streaming"] is False


# ── images（按成品张数与请求尺寸结算）───────────────────────────────────────────


_IMAGE_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def _images_upstream_b64(captured: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        # 精确路径断言（非子串）：防面路径再带 /v1 双拼成 /v1/v1/...
        assert str(request.url) == "http://engine.test/v1/images/generations"
        if captured is not None:
            captured["content"] = request.content
            captured["json"] = json.loads(request.content)
        body = json.loads(request.content)
        assert body["model"] == "internal-m1"
        return httpx.Response(
            200,
            json={
                "created": 1700000000,
                "data": [{"b64_json": _IMAGE_PNG}],
                "usage": {
                    "input_tokens": 100,
                    "input_tokens_details": {"image_tokens": 30, "text_tokens": 70, "cached_tokens": 10},
                    "output_tokens": 20,
                    "total_tokens": 120,
                },
                "size": body.get("size"),
            },
        )

    return handler


@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize(
    ("path", "multipart", "cap"),
    [
        ("images/generations", False, 256),
        ("images/edits", False, 1024),
        ("images/edits", True, 1024),
        ("audio/speech", False, 256),
        ("audio/transcriptions", True, 512),
        ("audio/translations", True, 512),
        ("audio/voices", True, 512),
        ("audio/voices", False, 512),
    ],
)
async def test_request_limit_by_operation(monkeypatch, path, multipart, cap, chunked):
    from llmpod.config.settings import settings

    monkeypatch.setattr(settings, "proxy_max_body_bytes", 256)
    monkeypatch.setattr(settings, "proxy_max_audio_body_bytes", 512)
    monkeypatch.setattr(settings, "proxy_max_image_edit_body_bytes", 1024)
    if multipart:
        req = httpx.Request("POST", "http://test", files={"file": ("x.bin", bytes(cap))})
        data = req.read()
        mime = req.headers["content-type"]
    else:
        data = json.dumps({"prompt": "a" * cap}).encode()
        mime = "application/json"

    async def chunks():
        yield data[:cap]
        yield data[cap:]

    async for c, *_ in _proxy_app_client([OPENAI_AUDIO_SPEECH]):
        resp = await c.post(
            f"/v1/{path}", headers={**AUTH, "Content-Type": mime}, content=chunks() if chunked else data
        )
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "body_too_large"
        assert f"max {cap} bytes" in resp.json()["error"]["message"]


@pytest.mark.parametrize("path", ["images/edits", "audio/transcriptions"])
async def test_large_media_upload_reaches_engine(monkeypatch, path):
    # 超过原 10 MiB 整包限制，图片由两个文件合并超限。
    image = path == "images/edits"
    files = (
        [("image[]", ("a.png", bytes(5 << 20))), ("image[]", ("b.png", bytes(5 << 20)))]
        if image
        else {"file": ("a.wav", bytes(10 << 20))}
    )

    def handler(request):
        assert len(request.content) > 10 << 20
        assert b"internal-m1" in request.content
        if image:
            assert request.content.count(b'name="image[]"') == 2
            return httpx.Response(200, json={"data": [{"b64_json": _IMAGE_PNG}]})
        return httpx.Response(200, json={"text": "hello"})

    async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
        monkeypatch.setattr(app_mod, "get_images_client" if image else "get_transcriptions_client", lambda *_: upstream)
        async for c, *_ in _proxy_app_client([OPENAI_IMAGES_EDITS, OPENAI_AUDIO_TRANSCRIPTIONS]):
            resp = await c.post(f"/v1/{path}", data={"model": "m1", "prompt": "cat"}, files=files, headers=AUTH)
            assert resp.status_code == 200


class TestImages:
    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_IMAGES_GENERATIONS]):
            yield value

    @pytest.fixture
    async def edits_client(self):
        async for value in _proxy_app_client([OPENAI_IMAGES_EDITS]):
            yield value

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.parametrize("face", ["generations", "edits"])
    async def test_image_timeout_overrides_only_request_read(self, monkeypatch, face, stream):
        from llmpod.config.settings import settings

        monkeypatch.setattr(settings, "upstream_image_timeout", 1200.0)
        monkeypatch.setattr(settings, "upstream_nonstream_timeout", 0.01)
        monkeypatch.setattr(settings, "upstream_ttfb_timeout", 0.01)

        async def handler(request):
            assert request.extensions["timeout"] == {"connect": 2, "read": 1230, "write": 1230, "pool": 4}
            await asyncio.sleep(0.03)
            return httpx.Response(200, json={"data": [{"b64_json": _IMAGE_PNG}]})

        timeout = httpx.Timeout(connect=2, read=330, write=3, pool=4)
        async with AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout) as upstream:
            monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: upstream)
            async for c, *_ in _proxy_app_client([OPENAI_IMAGES_GENERATIONS, OPENAI_IMAGES_EDITS]):
                body = {"model": "m1", "prompt": "cat", "stream": stream}
                if face == "edits":
                    resp = await c.post("/v1/images/edits", data=body, files={"image": ("x.png", b"png")}, headers=AUTH)
                else:
                    resp = await c.post("/v1/images/generations", json=body, headers=AUTH)
                assert resp.status_code == 200, resp.text
                assert upstream.timeout.read == 330

    @pytest.mark.parametrize("stream", [False, True])
    async def test_image_deadline_returns_504(self, client, monkeypatch, stream):
        from llmpod.config.settings import settings

        monkeypatch.setattr(settings, "upstream_image_timeout", 0.05)

        async def handler(request):
            await asyncio.sleep(10)

        c, *_ = client
        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: upstream)
            body = {"model": "m1", "prompt": "cat", "stream": stream}
            resp = await asyncio.wait_for(c.post("/v1/images/generations", json=body, headers=AUTH), timeout=2)
            assert resp.status_code == 504
            assert resp.json()["error"]["code"] == "upstream_timeout"

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.parametrize(
        "content",
        [
            b'{"data":[]}',
            b'{"created":1}',
            b'{"data":[null,{},{"url":""},{"b64_json":"%%%"},{"b64_json":"Zg=="}]}',
            b'{"error":{"message":"failed"},"data":[{"url":"https://example.org/image.png"}]}',
            b'{"data":',
            b"null",
        ],
    )
    async def test_no_image_response_is_upstream_error(self, client, monkeypatch, tmp_path, content, stream):
        """上游忽略 stream 回整包时，跟普通 JSON 一样校验并退还预扣。"""
        c, db, _, app = client
        _attach_logger(app, db, tmp_path)
        db.all(Route)[0].image_tiers = [{"price": "0.1"}]

        def handler(request):
            return httpx.Response(200, content=content, headers={"content-type": "application/json"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)
        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "cat", "n": 2, "stream": stream},
            headers=AUTH,
        )
        assert resp.status_code == 502
        assert "error" in resp.json()
        await asyncio.sleep(0.05)
        (row,) = db.all(RequestLog)
        assert row.status == "error"
        assert not row.image_count and not row.cost

    @pytest.mark.parametrize("stream", [False, True])
    async def test_image_error_does_not_remove_only_endpoint(self, client, monkeypatch, stream):
        c, _, _, app = client
        app.state.proxy.selector.health.threshold = 1
        responses = iter(
            [
                httpx.Response(
                    200,
                    content='data: {"type":"error","message":"blocked"}\n\n',
                    headers={"content-type": "text/event-stream"},
                )
                if stream
                else httpx.Response(200, json={"data": []}),
                httpx.Response(200, json={"data": [{"b64_json": _IMAGE_PNG}]}),
            ]
        )
        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: next(responses)))
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)
        url = "/v1/images/generations"
        first = await c.post(url, json={"model": "m1", "prompt": "blocked", "stream": stream}, headers=AUTH)
        assert first.status_code == (200 if stream else 502)
        second = await c.post(url, json={"model": "m1", "prompt": "cat"}, headers=AUTH)
        assert second.status_code == 200

    @pytest.mark.parametrize(
        ("mode", "requested", "sizes", "tier", "cost"),
        [
            ("json", "auto", {"1536x1024": 1}, 2048, "0.4"),
            ("stream", "auto", {"768x512": 1, "1536x1024": 1}, None, "0.5"),
            ("file", None, {"1x1": 1}, 512, "0.02"),
            ("url", "auto", {"": 1}, 1024, "0.1"),
            ("edit", "auto", {"1536x1024": 1}, 2048, "0.4"),
            ("json", "800x800", None, 1024, "0.1"),
        ],
    )
    async def test_image_hold_and_settlement(self, client, monkeypatch, tmp_path, mode, requested, sizes, tier, cost):
        import base64
        from unittest.mock import AsyncMock, Mock

        from llmpod.apps.proxyserver.billing import HeldReservation

        c, db, _, app = client
        _attach_logger(app, db, tmp_path)
        db.all(ModelEndpoint)[0].operations = [OPENAI_IMAGES_GENERATIONS, OPENAI_IMAGES_EDITS]
        db.all(Route)[0].image_tiers = [
            {"until_edge": 512, "price": "0.02"},
            {"until_edge": 1024, "price": "0.1"},
            {"until_edge": 2048, "price": "0.4"},
            {"price": "0.2"},
        ]
        held = Mock(spec=HeldReservation)
        app.state.proxy.billing = AsyncMock()
        app.state.proxy.billing.hold.return_value = held

        def handler(request):
            image = {"url": "https://example.org/final.png"}
            if mode == "stream":
                final = {"type": "image_generation.completed", **image}
                events = [
                    {"type": "image_generation.partial_image", "size": "4096x4096", **image},
                    {**final, "index": 0, "size": "768x512"},
                    {**final, "index": 0, "size": "768x512"},
                    {**final, "index": 1, "size": "1536x1024"},
                    {**final, "index": 2, "size": "4096x4096"},
                ]
                wire = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
                return httpx.Response(200, text=wire, headers={"content-type": "text/event-stream"})
            if mode == "file":
                return httpx.Response(200, content=base64.b64decode(_IMAGE_PNG), headers={"content-type": "image/png"})
            if mode == "url":
                return httpx.Response(200, json={"data": [image], "usage": {"image_sizes": {"4096x4096": 2}}})
            if mode == "edit":
                return httpx.Response(200, json={"data": [{**image, "size": "1536x1024"}], "size": "auto"})
            return httpx.Response(200, json={"size": "1536x1024", "data": [image]})

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_images_client", lambda *_: upstream)
            body = {"model": "m1", "prompt": "a cat", "n": 2, "stream": mode == "stream"}
            if requested:
                body["size"] = requested
            if mode == "edit":
                resp = await c.post("/v1/images/edits", data=body, files={"image": ("x.png", b"png")}, headers=AUTH)
            else:
                resp = await c.post("/v1/images/generations", json=body, headers=AUTH)
        assert resp.status_code == 200
        await asyncio.gather(*app.state.proxy.log_tasks)
        (row,) = db.all(RequestLog)
        assert app.state.proxy.billing.hold.await_args.args[2] == Decimal("0.8" if sizes else "0.2")
        held.settle.assert_awaited_once()
        assert held.settle.await_args.args[0] == row.cost == Decimal(cost)
        assert held.settle.await_args.kwargs["meta"].get("image_sizes") == sizes
        assert (row.image_size, row.image_size_tier) == (requested, tier)
        assert row.usage_estimated == (mode == "url")
        assert row.image_count == (2 if mode == "stream" else 1)

    async def test_short_batch_bills_delivered_images(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        # 图档表定价：≤1024 档 0.1 元/张
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]
        captured: dict = {}
        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_images_upstream_b64(captured)), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "a cat", "n": 2, "size": "1024x768", "vllm_xargs": {"kv": 1}},
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"][0]["b64_json"] == _IMAGE_PNG
        # vllm_xargs（vLLM 私有扩展口）不透传上游
        assert "vllm_xargs" not in captured["json"]

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.operation == "openai.images_generations"
        assert row.image_count == 1  # 请求 2 张，实际收到 1 张
        assert row.usage_source == "delivered"
        assert row.upstream_usage == body["usage"]
        assert (row.prompt_tokens, row.completion_tokens, row.total_tokens, row.cached_tokens) == (0, 0, 0, None)
        assert int(redis.store.get("llmpod:quota:key:1", 0)) == 0
        assert row.image_size_tier == 1024  # 命中档上界
        assert row.image_size == "1024x768"  # 请求原始 size 串（对账用）
        assert row.cost == Decimal("0.1")
        assert row.status == "success"

    async def test_file_path_stripped_and_logged_without_raw_base64(self, client, monkeypatch, tmp_path):
        """响应剔除容器内 file_path；落账快照里 b64_json 换成占位符，客户端仍拿完整图。"""
        c, db, _, app = client
        _attach_logger(app, db, tmp_path)
        db.all(Route)[0].image_tiers = [{"until_edge": 1024, "price": "0.1"}]

        def handler(request):
            return httpx.Response(
                200,
                json={
                    "created": 1700000000,
                    "data": [{"b64_json": _IMAGE_PNG, "file_path": "/outputs/x.png", "size": "1024x1024"}],
                },
            )

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "a cat", "size": "1024x1024"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        item = resp.json()["data"][0]
        assert item["b64_json"] == _IMAGE_PNG
        assert "file_path" not in item

        await asyncio.gather(*app.state.proxy.log_tasks)
        (row,) = db.all(RequestLog)
        stored = json.loads(app.state.proxy.logger._store.get(row.response_ref))
        assert "b64_json omitted" in stored["data"][0]["b64_json"]
        assert "file_path" not in stored["data"][0]

    async def test_oversized_image_response_is_502_and_logged_as_error(self, client, monkeypatch, tmp_path):
        from llmpod.apps.proxyserver.protocol.images import ImagesAdapter

        c, db, _, app = client
        _attach_logger(app, db, tmp_path)
        monkeypatch.setattr(ImagesAdapter, "max_response_bytes", 100)

        def handler(request):
            return httpx.Response(
                200,
                json={"created": 1700000000, "data": [{"b64_json": _IMAGE_PNG}], "pad": "x" * 200},
            )

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "a cat"},
            headers=AUTH,
        )
        assert resp.status_code == 502
        assert resp.json()["error"]["code"] == "bad_gateway"
        await asyncio.gather(*app.state.proxy.log_tasks)
        (row,) = db.all(RequestLog)
        assert row.status == "error" and row.http_status == 502
        assert not row.image_count and not row.cost

    @pytest.mark.parametrize("n", [False, 0, -1, "1.5", "9" * 5000])
    async def test_invalid_count_rejected_before_forward(self, client, monkeypatch, n):
        c, *_ = client
        monkeypatch.setattr(app_mod, "get_images_client", lambda *_: pytest.fail("unexpected upstream request"))
        resp = await c.post("/v1/images/generations", json={"model": "m1", "prompt": "cat", "n": n}, headers=AUTH)
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "invalid_n"

    @pytest.mark.parametrize("n", ["3", "+3", "3.0"])
    async def test_edits_multipart_n_string_bills_real_count(self, edits_client, monkeypatch, tmp_path, n):
        """edits（multipart 入站）：n 是字符串字段（表单恒 str）也要按真张数计费。"""
        c, db, redis, app = edits_client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]

        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(
                200,
                json={"created": 1700000000, "data": [{"b64_json": _IMAGE_PNG}] * 3},
            )

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/edits",
            data={"model": "m1", "prompt": "a cat", "n": n, "size": "1024x1024"},
            files={"image": ("a.png", b"fake-png", "image/png")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert b'name="n"\r\n\r\n3\r\n' in captured["content"]
        await asyncio.gather(*app.state.proxy.log_tasks)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.operation == "openai.images_edits"
        assert row.image_count == 3  # 字符串 "3" 按真张数，不退回 1
        assert row.image_size == "1024x1024"  # multipart 字段也是原始串
        assert row.cost == Decimal("0.3")


# ── voices（归属隔离 + 换名转发）───────────────────────────────────────────


class TestVoices:
    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_AUDIO_SPEECH]):
            yield value

    @pytest.mark.parametrize("action", ["move", "remove"])
    async def test_external_voice_protects_endpoint_until_deleted(self, client, monkeypatch, action):
        from llmpod.apps.proxyserver import voices_api
        from llmpod.core.exceptions import Conflict
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.apps.webserver.services.endpoint_service import delete_endpoint, update_endpoint

        c, db, *_ = client
        endpoint = db.all(ModelEndpoint)[0]
        endpoint.deployment_id = None
        endpoint.engine_type = "external"
        calls = []

        def handler(request):
            calls.append((request.method, request.url.host))
            if request.method == "DELETE":
                if action == "move":
                    return httpx.Response(204)
                return httpx.Response(404, json={"error": {"code": "voice_not_found"}})
            return httpx.Response(200, json={"success": True})

        async def change():
            if action == "move":
                await update_endpoint(db, endpoint_id=10, api_base="http://other.test")
            else:
                await delete_endpoint(db, endpoint_id=10)

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(voices_api, "get_shared_client", lambda: upstream)
            resp = await c.post("/v1/audio/voices", json={"model": "m1", "name": "demo"}, headers=AUTH)
            assert resp.status_code == 200
            with pytest.raises(Conflict):
                await change()
            assert db.all(RouteBinding) and endpoint.api_base == "http://engine.test"
            await update_endpoint(db, endpoint_id=10, enabled=False, api_key="rotated")
            deleted = await c.delete("/v1/audio/voices/" + resp.json()["id"], headers=AUTH)
            assert deleted.status_code == 200 and not db.all(VoiceMapping)
            await change()
        assert calls == [("POST", "engine.test"), ("DELETE", "engine.test")]

    @pytest.mark.parametrize(
        "action", ["missing", "wrong_deployment", "missing_replica", "failed", "not_found", "pending", "invalid"]
    )
    async def test_unconfirmed_voice_delete_keeps_mapping(self, client, monkeypatch, action):
        from llmpod.apps.proxyserver import voices_api
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import AuditLog

        c, db, *_ = client
        endpoint = db.all(ModelEndpoint)[0]
        endpoint.deployment_id = "dep-1" if action == "missing_replica" else None
        endpoint.model_deployment_replica_id = None
        row = db.preload(
            VoiceMapping(
                id=1,
                api_key_id=1,
                display_name="demo",
                engine_name="t0k1abcdef",
                platform_id="voice_demo",
                endpoint_id=99 if action == "missing" else 10,
                deployment_id="dep-1" if action in ("wrong_deployment", "missing_replica") else None,
            )
        )
        calls = []

        def handler(request):
            calls.append(request.url.host)
            if action == "not_found":
                return httpx.Response(404, json={"detail": "Not Found"})
            if action == "pending":
                return httpx.Response(202)
            if action == "invalid":
                return httpx.Response(200, text="<html>Not found</html>")
            return httpx.Response(200, json={"success": False, "error": "failed"})

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(voices_api, "get_shared_client", lambda: upstream)
            resp = await c.delete("/v1/audio/voices/voice_demo", headers=AUTH)
        if action in ("missing", "wrong_deployment", "missing_replica"):
            assert resp.status_code == 503 and not calls
        else:
            assert resp.status_code == 502 and calls == ["engine.test"]
        assert db.all(VoiceMapping) == [row]
        assert not db.all(AuditLog)

    async def test_failed_registration_does_not_create_mapping(self, client, monkeypatch):
        from llmpod.apps.proxyserver import voices_api
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import AuditLog

        c, db, *_ = client
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"success": False}))
        async with AsyncClient(transport=transport) as upstream:
            monkeypatch.setattr(voices_api, "get_shared_client", lambda: upstream)
            resp = await c.post("/v1/audio/voices", json={"model": "m1", "name": "demo"}, headers=AUTH)
        assert resp.status_code == 502
        assert not db.all(VoiceMapping) and not db.all(AuditLog)

    async def test_stale_external_registration_is_not_forwarded(self, client, monkeypatch):
        from llmpod.apps.proxyserver import voices_api
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        c, db, _, app = client
        endpoint = db.all(ModelEndpoint)[0]
        endpoint.deployment_id = None
        await app.state.proxy.rebuild(db)
        endpoint.api_base = "http://other.test"
        monkeypatch.setattr(voices_api, "get_shared_client", lambda: pytest.fail("stale endpoint"))
        resp = await c.post("/v1/audio/voices", json={"model": "m1", "name": "demo"}, headers=AUTH)
        assert resp.status_code == 503 and not db.all(VoiceMapping)

    async def test_voices_reject_without_auth_not_500(self, client):
        """鉴权失败三端点都 401（HandledError 有捕获点），拒绝也盖请求号。"""
        c, *_ = client
        resp = await c.get("/v1/audio/voices")
        assert resp.status_code == 401
        assert resp.headers.get("x-request-id")
        resp = await c.post(
            "/v1/audio/voices",
            data={"model": "m1", "name": "x"},
            files={"audio_sample": ("a.wav", b"fake", "audio/wav")},
        )
        assert resp.status_code == 401
        resp = await c.delete("/v1/audio/voices/voice_aaa111")
        assert resp.status_code == 401

    async def test_voices_unknown_model_404(self, client):
        c, *_ = client
        resp = await c.get("/v1/audio/voices", params={"model": "nope"}, headers=AUTH)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "model_not_found"

    async def test_create_rejects_overlong_name(self, client):
        """展示名超列宽（String(255)）前置拦 400：超宽 flush 会 DataError 500
        且引擎侧已注册出孤儿音色。"""
        c, *_ = client
        resp = await c.post(
            "/v1/audio/voices",
            data={"model": "m1", "name": "x" * 300},
            files={"audio_sample": ("a.wav", b"fake", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "invalid_voice_name"

    async def test_create_rejects_engine_like_name(self, client):
        """形似引擎唯一名的入参一律拒收，与超宽名同用 invalid_voice_name。"""
        c, *_ = client
        resp = await c.post(
            "/v1/audio/voices",
            data={"model": "m1", "name": "t0k1abcdef"},
            files={"audio_sample": ("a.wav", b"fake", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "invalid_voice_name"

    async def test_delete_nonexistent_voice_404_voice_not_found(self, client):
        """删除查无此名回 404 + voice_not_found（与合成面错误码统一）。"""
        c, *_ = client
        resp = await c.delete("/v1/audio/voices/voice_missing", headers=AUTH)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "voice_not_found"

    async def test_create_flush_integrity_error_maps_409(self, client, monkeypatch):
        """并发同名注册撞唯一索引（预检后的窗口）：flush 的 IntegrityError 回
        与预检同款 409，不打穿成 500。"""
        from sqlalchemy.exc import IntegrityError

        c, db, redis, app = client

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"name": "t0k1whatever"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        from llmpod.apps.proxyserver import voices_api

        monkeypatch.setattr(voices_api, "get_shared_client", lambda: fake_client)

        async def _raising_flush():
            raise IntegrityError("INSERT ... voice_mapping ...", {}, Exception("duplicate key"))

        monkeypatch.setattr(db, "flush", _raising_flush)

        resp = await c.post(
            "/v1/audio/voices",
            data={"model": "m1", "name": "dup"},
            files={"audio_sample": ("a.wav", b"fake", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 409

    async def test_list_only_own_voices(self, client):
        """list 只回本 Key 的映射行（不透传引擎全量）。"""
        c, db, *_ = client
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="myvoice",
                api_key_id=1,
                engine_name="t0k1abcdef",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )
        # 别人的 Key 的音色（不可见）
        db.preload(
            VoiceMapping(
                id=2,
                platform_id="voice_bbb222",
                display_name="othervoice",
                api_key_id=99,
                engine_name="t0k99zzzz",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )
        resp = await c.get("/v1/audio/voices", headers=AUTH)
        assert resp.status_code == 200
        body = resp.json()
        names = [v["name"] for v in body["uploaded_voices"]]
        assert names == ["myvoice"]
        assert "engine_name" not in json.dumps(body)  # 引擎真名永不示出

    @pytest.mark.parametrize("second_down", [True, False])
    async def test_list_voices_for_model(self, client, monkeypatch, second_down):
        from llmpod.apps.proxyserver import voices_api
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        c, db, *_ = client
        db.all(ModelEndpoint)[0].engine_type = "vllm-omni"
        db.preload(
            ModelEndpoint(
                id=11,
                deployment_id="dep-1",
                model_deployment_replica_id="replica-11",
                protocol="openai",
                engine_type="vllm-omni",
                api_base="http://second.test",
                served_model="internal-m1",
                name="other",
                operations=[OPENAI_AUDIO_SPEECH],
                enabled=True,
                health_status="healthy",
            )
        )
        db.preload(RouteBinding(id=2, route_id=1, endpoint_id=11, weight=1, priority=10, enabled=True))
        for i, (key, deployment, endpoint, display) in enumerate(
            [
                (1, "dep-1", 10, "mine"),
                (1, "dep-2", 10, "other-model"),
                (1, "dep-1", 12, "other-replica"),
                (1, "dep-1", 10, "lost"),
                (2, "dep-1", 10, "other-key"),
                (1, "dep-1", 11, "second"),
            ],
            start=1,
        ):
            db.preload(
                VoiceMapping(
                    id=i,
                    platform_id=f"voice_{i}",
                    display_name=display,
                    api_key_id=key,
                    engine_name=f"t0k{key}test{i}",
                    deployment_id=deployment,
                    endpoint_id=endpoint,
                )
            )

        def handler(request):
            if request.url.host == "second.test":
                if second_down:
                    return httpx.Response(503)
                return httpx.Response(
                    200,
                    json={
                        "voices": ["shared", "mine", "default", "only-second"],
                        "uploaded_voices": [{"id": "t0k1test6"}],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "voices": [
                        "default",
                        "  ",
                        "shared",
                        "only-first",
                        "shared",
                        "mine",
                        "t0k1test1",
                        "t0k2test5",
                        "private",
                        "t0k9unlisted",
                    ],
                    "uploaded_voices": [{"id": v} for v in ["t0k1test1", "t0k1test2", "t0k2test5", "private"]],
                },
            )

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(voices_api, "get_shared_client", lambda: upstream)
            resp = await c.get("/v1/audio/voices?model=m1", headers=AUTH)
        assert resp.status_code == 200
        assert resp.json()["voices"] == ([] if second_down else ["shared"])
        assert {v["name"] for v in resp.json()["uploaded_voices"]} == ({"mine"} if second_down else {"mine", "second"})
        assert "t0k" not in resp.text

    @pytest.mark.parametrize("failed", [False, True])
    async def test_list_omni_placeholder_or_failure(self, client, monkeypatch, failed):
        from llmpod.apps.proxyserver import voices_api

        c, db, *_ = client
        db.all(ModelEndpoint)[0].engine_type = "vllm-omni"

        def handler(request):
            if failed:
                return httpx.Response(500)
            return httpx.Response(200, json={"voices": ["default"], "uploaded_voices": []})

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(voices_api, "get_shared_client", lambda: upstream)
            resp = await c.get("/v1/audio/voices?model=m1", headers=AUTH)
        if failed:
            assert resp.status_code == 502
            assert resp.json()["error"]["code"] == "voice_list_unavailable"
        else:
            assert resp.json() == {"voices": [], "uploaded_voices": []}

    async def test_create_swaps_name_and_consent(self, client, monkeypatch):
        """注册：上游收到的 name 是网关生成的引擎名（不是调用方起的名）。"""
        c, db, redis, app = client

        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, json={"success": True})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        # voices_api 直接用共享池：patch get_shared_client 的返回
        from llmpod.apps.proxyserver import voices_api

        monkeypatch.setattr(voices_api, "get_shared_client", lambda: fake_client)

        resp = await c.post(
            "/v1/audio/voices",
            data={"model": "m1", "name": "xiaoming", "ref_text": "参考文字"},
            files={"audio_sample": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["name"] == "xiaoming"  # 展示名回显
        assert body["id"].startswith("voice_")  # 平台 id
        assert "engine_name" not in body

        # 上游表单：name 已换、consent 已代填、调用方名不泄漏
        content = captured["content"].decode("latin-1")
        assert "xiaoming" not in content
        assert "consent" in content
        assert "llmpod:t0:u1:" in content  # 代填值：租户 0（平台直发）+ Key id 1 + 时间戳
        assert "t0k1" in content  # 引擎名前缀（t{租户}k{key}）

        # 映射行已落
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import AuditLog

        rows = [r for r in db.all(VoiceMapping) if r.api_key_id == 1]
        assert len(rows) == 1
        assert rows[0].display_name == "xiaoming"
        assert rows[0].engine_name.startswith("t0k1")
        # 注册成功落审计行（actor=system，Key 身份在 detail）
        audits = db.all(AuditLog)
        assert len(audits) == 1
        assert (audits[0].action, audits[0].result, audits[0].resource_type) == ("create", "success", "voice")
        assert audits[0].resource_id == body["id"]
        assert audits[0].detail["api_key_id"] == 1
        assert resp.headers.get("x-request-id")  # 成功路径也盖请求号

    async def test_create_uppercase_name_normalized(self, client, monkeypatch):
        """展示名归一：注册 XiaoMing 落 xiaoming（与 omni 小写归一同口径）。"""
        c, db, *_ = client

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"success": True})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        from llmpod.apps.proxyserver import voices_api

        monkeypatch.setattr(voices_api, "get_shared_client", lambda: fake_client)
        resp = await c.post(
            "/v1/audio/voices",
            data={"model": "m1", "name": "XiaoMing"},
            files={"audio_sample": ("a.wav", b"fake-audio", "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.json()["name"] == "xiaoming"

    @pytest.mark.parametrize("voice", ["xiaoming", "voice_aaa111"])
    @pytest.mark.parametrize("deployment, other", [("dep-1", "dep-2"), ("dep-1", "dep-1"), (None, None)])
    async def test_voice_restricts_selection_and_retry(self, client, monkeypatch, voice, deployment, other):
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        c, db, *_ = client
        route = db.all(Route)[0]
        route.failover_enabled = True
        route.failover_max_retries = 2
        db.all(ModelEndpoint)[0].deployment_id = deployment
        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="xiaoming",
                api_key_id=1,
                engine_name="t0k1abcdef",
                deployment_id=deployment,
                endpoint_id=10,
            )
        )
        # 优先级更高的端点没有音色；外部端点的 deployment_id 同为 NULL。
        db.preload(
            ModelEndpoint(
                id=11,
                deployment_id=other,
                model_deployment_replica_id="replica-11" if other else None,
                protocol="openai",
                engine_type="external",
                api_base="http://second.test",
                served_model="other",
                name="other",
                operations=[OPENAI_AUDIO_SPEECH],
                enabled=True,
                health_status="healthy",
            )
        )
        db.preload(RouteBinding(id=2, route_id=1, endpoint_id=11, weight=1, priority=10, enabled=True))
        seen = []

        def handler(request):
            seen.append(request.url.host)
            if request.url.host == "engine.test":
                assert json.loads(request.content)["voice"] == "t0k1abcdef"
                return httpx.Response(500)
            return httpx.Response(200, content=b"audio")

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: upstream)
            body = {"model": "m1", "input": "hello", "voice": voice}
            resp = await c.post("/v1/audio/speech", json=body, headers=AUTH)
            assert resp.status_code == 502
            assert seen == ["engine.test"]
            # 预置音色仍能用原路由中其他端点。
            resp = await c.post("/v1/audio/speech", json={**body, "voice": "vivian"}, headers=AUTH)
            assert resp.status_code == 200
            assert seen[-1] == "second.test"

    async def test_speech_resolves_display_name_to_engine_name(self, client, monkeypatch, tmp_path):
        """speech 的 voice 三级解析：填展示名 → 换引擎名转发。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="xiaoming",
                api_key_id=1,
                engine_name="t0k1abcdef",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )

        seen_voices: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_voices.append(json.loads(request.content)["voice"])
            return httpx.Response(200, content=b"wav-bytes", headers={"content-type": "audio/wav"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "xiaoming"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert seen_voices == ["t0k1abcdef"]  # 上游收到引擎名
        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        # 落账快照记客户端原值：引擎唯一名「永不示出」，不进 BodyStore 请求块
        # （租户侧日志详情可读请求体，改写只进转发副本）
        raw_block = app.state.proxy.logger._store.get(rows[0].request_ref)
        assert json.loads(raw_block)["voice"] == "xiaoming"
        assert b"t0k1abcdef" not in raw_block

    async def test_speech_speaker_alias_and_dict_form_resolve(self, client, monkeypatch):
        """speaker 别名与 dict 形态同样过归属解析换引擎名，且收敛到 voice 单键。"""
        c, db, *_ = client
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="xiaoming",
                api_key_id=1,
                engine_name="t0k1abcdef",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(200, content=b"wav-bytes", headers={"content-type": "audio/wav"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_speech_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hi", "speaker": "xiaoming"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hi", "voice": {"id": "xiaoming"}},
            headers=AUTH,
        )
        assert resp.status_code == 200
        # 上游两次都收到引擎名，且只见 voice 单键（speaker 别名被收敛掉）
        assert [b["voice"] for b in seen] == ["t0k1abcdef", "t0k1abcdef"]
        assert all("speaker" not in b for b in seen)

    async def test_speech_engine_name_via_alias_paths_rejected(self, client):
        """形状守卫覆盖三条入参路：voice str / speaker 别名 / dict 的 id。"""
        c, *_ = client
        for payload in (
            {"voice": "t0k1abcdef"},
            {"speaker": "t0k1abcdef"},
            {"voice": {"id": "t0k1abcdef"}},
        ):
            resp = await c.post(
                "/v1/audio/speech",
                json={"model": "m1", "input": "hello", **payload},
                headers=AUTH,
            )
            assert resp.status_code == 404
            assert resp.json()["error"]["code"] == "voice_not_found"

    async def test_speech_rejects_engine_name_shape(self, client):
        """形状守卫：形似引擎真名的 voice 一律拒（防泄漏名冒用）。"""
        c, *_ = client
        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "t0k1abcdef"},
            headers=AUTH,
        )
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "voice_not_found"

    async def test_speech_voice_not_authorized_unified_message(self, client):
        """别人 Key 的平台 id：与查无此名同一文案（防枚举）。"""
        c, db, *_ = client
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(
            VoiceMapping(
                id=2,
                platform_id="voice_bbb222",
                display_name="other",
                api_key_id=99,
                engine_name="t0k99zzzz",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )
        resp = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "voice_bbb222"},
            headers=AUTH,
        )
        assert resp.status_code == 404
        body = resp.json()["error"]
        assert body["code"] == "voice_not_found"
        # 与「查无此名」文案一致（同 message）
        resp2 = await c.post(
            "/v1/audio/speech",
            json={"model": "m1", "input": "hello", "voice": "voice_none999"},
            headers=AUTH,
        )
        assert resp2.json()["error"]["message"] == body["message"]

    async def test_delete_requires_ownership(self, client):
        """删除别人的音色 → 404（统一文案），映射行不动，归属拒绝落 failed 审计行。"""
        c, db, *_ = client
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import AuditLog

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(
            VoiceMapping(
                id=2,
                platform_id="voice_bbb222",
                display_name="other",
                api_key_id=99,
                engine_name="t0k99zzzz",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )
        resp = await c.delete("/v1/audio/voices/voice_bbb222", headers=AUTH)
        assert resp.status_code == 404
        assert len([r for r in db.all(VoiceMapping) if r.platform_id == "voice_bbb222"]) == 1
        # 尝试性删除留 failed 审计线索（与管理端失败审计同口径）
        audits = db.all(AuditLog)
        assert len(audits) == 1
        assert (audits[0].action, audits[0].result) == ("delete", "failed")
        assert audits[0].detail["reason"] == "not_permitted"

    async def test_delete_own_voice(self, client, monkeypatch):
        """删除自己的：上游按引擎名删 + 映射行删除 + success 审计行。"""
        c, db, *_ = client
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import AuditLog

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="xiaoming",
                api_key_id=1,
                engine_name="t0k1abcdef",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )

        def handler(request: httpx.Request) -> httpx.Response:
            # 精确路径断言：voices 面路径不带版本根（拼接前 normalize_api_base 已补 /v1）
            assert str(request.url) == "http://engine.test/v1/audio/voices/t0k1abcdef"
            return httpx.Response(200, json={"success": True})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        from llmpod.apps.proxyserver import voices_api

        monkeypatch.setattr(voices_api, "get_shared_client", lambda: fake_client)

        resp = await c.delete("/v1/audio/voices/voice_aaa111", headers=AUTH)
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        # 上游收到的删除路径带引擎名（不是平台 id），精确断言在 handler 内
        assert len([r for r in db.all(VoiceMapping) if r.platform_id == "voice_aaa111"]) == 0
        audits = db.all(AuditLog)
        assert [(a.action, a.result) for a in audits] == [("delete", "success")]

    @pytest.mark.parametrize(
        "upstream_status,kept",
        [
            (404, False),  # 引擎确无此音色：按已删收敛，删权威行
            (429, True),  # 引擎限流：音色可能还活着，保留行回 429
            (401, True),  # 端点 Key 配错：同上保留
            (500, True),  # 引擎侧错误：保留行回 502
        ],
    )
    async def test_delete_upstream_status_matrix(self, client, monkeypatch, upstream_status, kept):
        """删除终态只认 404：其余 4xx/5xx 保留映射行回错误，不把权威记录删成孤儿。"""
        c, db, *_ = client
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import AuditLog

        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="xiaoming",
                api_key_id=1,
                engine_name="t0k1abcdef",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
                updated_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
            )
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(upstream_status, json={"error": "x"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        from llmpod.apps.proxyserver import voices_api

        monkeypatch.setattr(voices_api, "get_shared_client", lambda: fake_client)

        resp = await c.delete("/v1/audio/voices/voice_aaa111", headers=AUTH)
        rows = [r for r in db.all(VoiceMapping) if r.platform_id == "voice_aaa111"]
        if kept:
            assert resp.status_code in (429, 502)
            assert len(rows) == 1  # 权威行保留
            assert not db.all(AuditLog)  # 未达终态不落审计
        else:
            assert resp.status_code == 200
            assert len(rows) == 0
            assert [(a.action, a.result) for a in db.all(AuditLog)] == [("delete", "success")]

    async def test_delete_rejected_during_maintenance(self, client, monkeypatch):
        """维护态与 list/create 同门：租户 Key 删除被 503 拒，映射行不动。"""
        c, db, redis, app = client
        from llmpod.apps.proxyserver import snapshot as snap
        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
        from llmpod.models import ApiKey, Tenant

        now = datetime(2024, 1, 2, tzinfo=timezone.utc)
        db.preload(Tenant(id=5, name="t5", status="active", created_at=now, updated_at=now))
        db.preload(
            ApiKey(
                id=2,
                key_hash=_hash("sk-tenant-key"),
                tenant_id=5,
                name="kt",
                allowed_models=["m1"],
                rpm_limit=None,
                tpm_limit=None,
                total_token_quota=None,
                model_token_quotas={},
                status="active",
                expires_at=None,
                created_at=now,
                updated_at=now,
            )
        )
        db.preload(
            VoiceMapping(
                id=1,
                platform_id="voice_aaa111",
                display_name="xiaoming",
                api_key_id=2,
                engine_name="t0k5abcdef",
                deployment_id="dep-1",
                endpoint_id=10,
                created_at=now,
                updated_at=now,
            )
        )
        monkeypatch.setattr(snap, "get_maintenance", _maintenance_stub(True))

        resp = await c.delete("/v1/audio/voices/voice_aaa111", headers={"Authorization": "Bearer sk-tenant-key"})
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "maintenance"
        assert len([r for r in db.all(VoiceMapping) if r.platform_id == "voice_aaa111"]) == 1


# ── 2026-12-11 外部实测四项跟进：图片 SSE 流式 / JSON data URL / 未捕获兜底 ──


class TestImagesSSE:
    """图片流式：事件逐帧透传（预览不被缓冲）、completed 收尾、只按完成张数结算。"""

    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_IMAGES_GENERATIONS]):
            yield value

    async def test_stream_events_forwarded_and_billed(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]

        def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "http://engine.test/v1/images/generations"
            body = json.loads(request.content)
            assert body["stream"] is True
            frames = [
                {"type": "image_generation.partial_image", "b64_json": "cHJldmlldw==", "partial_image_index": 0},
                {"type": "image_generation.partial_image", "b64_json": "cHJldmlldw==", "partial_image_index": 1},
                {
                    "type": "image_generation.completed",
                    "model": "internal-m1",
                    "b64_json": _IMAGE_PNG,
                    "usage": {"input_tokens": 30, "output_tokens": 70, "total_tokens": 100, "images": 99},
                },
            ]
            wire = b"".join(f"data: {json.dumps(e)}\n\n".encode() for e in frames)
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "a cat", "stream": True, "n": 2, "size": "1024x768"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = (await resp.aread()).decode()
        # 事件逐帧透传：预览帧与终态帧都在
        assert '"type": "image_generation.partial_image"' in text
        assert '"type": "image_generation.completed"' in text
        assert text.count("event: image_generation.partial_image") == 2
        assert text.count("event: image_generation.completed") == 1
        assert '"model": "m1"' in text and "internal-m1" not in text
        assert "upstream_usage" not in text

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "success"  # completed 事件收尾（不是 interrupted）
        assert row.image_count == 1  # 预览不计费，终图不足 n 张按实结算
        assert row.cost == Decimal("0.1")
        assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (0, 0, 0)
        assert row.usage_source == "delivered"
        assert row.upstream_usage == {"input_tokens": 30, "output_tokens": 70, "total_tokens": 100}
        assert row.image_size_tier == 1024

    @pytest.mark.parametrize(
        ("tail", "status"),
        [
            ("", "interrupted"),
            ("data: [DONE]\n\n", "interrupted"),
            ('event: error\ndata: {"message": "failed"}\n\n', "error"),
            ('data: {"type":"error","error":{"message":"failed"}}\n\n', "error"),
            ('data: {"type":"image_generation.completed","usage":{"images":3}}\n\n', "error"),
            ('data: {"type":"image_generation.completed","b64_json":"%%%"}\n\n', "error"),
            (
                'event: image_generation.partial_image\ndata: {"type":"image_generation.completed",'
                '"url":"https://cdn.example.org/preview.png"}\n\n',
                "error",
            ),
            ('data: {"type":\n\n', "error"),
        ],
    )
    async def test_sse_no_final_image_is_not_billable(self, client, monkeypatch, tmp_path, tail, status):
        c, db, _, app = client
        _attach_logger(app, db, tmp_path)
        db.all(Route)[0].image_tiers = [{"price": "0.1"}]
        preview = {"model": "internal-m1", "b64_json": _IMAGE_PNG}
        wire = f"event: image_generation.partial_image\ndata: {json.dumps(preview)}\n\n{tail}"

        def handler(request):
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)
        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "cat", "stream": True, "n": 2},
            headers=AUTH,
        )
        assert resp.status_code == 200
        await asyncio.sleep(0.05)
        (row,) = db.all(RequestLog)
        assert row.status == status
        assert not row.cost and not row.image_count
        assert '"type": "image_generation.partial_image"' in resp.text
        assert "internal-m1" not in resp.text
        if status == "error":
            assert "event: error" in resp.text

    @pytest.mark.parametrize("completed", [False, True])
    async def test_stream_failed_event_billed_as_error(self, client, monkeypatch, tmp_path, completed):
        """流内 failed 事件：帧透传 + 状态落 error（HTTP 已是 200，靠事件标记）。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]

        def handler(request: httpx.Request) -> httpx.Response:
            frames = [
                {"type": "image_generation.partial_image", "b64_json": "cHJldmlldw==", "partial_image_index": 0},
                {"type": "image_generation.failed", "error": {"message": "moderation blocked"}},
            ]
            if completed:
                frames.insert(1, {"type": "image_generation.completed", "b64_json": _IMAGE_PNG})
            wire = b"".join(f"data: {json.dumps(e)}\n\n".encode() for e in frames)
            return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "a cat", "stream": True, "n": 2, "size": "1024x768"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        text = (await resp.aread()).decode()
        assert '"type": "image_generation.failed"' in text

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert rows[0].status == "error"
        if completed:
            assert rows[0].image_count == 1 and rows[0].cost == Decimal("0.1")
        else:
            assert not rows[0].cost and not rows[0].image_count


class TestImagesEditsJSON:
    """图片编辑 JSON 形态：官方 images 数组的 data URL 物化成 multipart 文件件。"""

    @pytest.fixture
    async def edits_client(self):
        async for value in _proxy_app_client([OPENAI_IMAGES_EDITS]):
            yield value

    async def test_data_url_materialized_to_multipart(self, edits_client, monkeypatch, tmp_path):
        c, db, redis, app = edits_client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]

        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "http://engine.test/v1/images/edits"
            assert request.headers["content-type"].startswith("multipart/form-data")
            captured["content"] = request.content
            return httpx.Response(200, json={"created": 1700000000, "data": [{"b64_json": _IMAGE_PNG}]})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        import base64

        png_b64 = base64.b64encode(b"fake-png-bytes").decode()
        mask_b64 = base64.b64encode(b"mask-only-bytes").decode()
        resp = await c.post(
            "/v1/images/edits",
            json={
                "model": "m1",
                "prompt": "a cat",
                "images": [
                    {"image_url": f"data:image/png;base64,{png_b64}"},
                    f"data:image/jpeg;base64,{png_b64}",
                ],
                "mask": f"data:image/png;base64,{mask_b64}",
                "n": 2,
                "size": "1024x768",
            },
            headers=AUTH,
        )
        assert resp.status_code == 200
        # 物化出的上游表单：两张 image[] 文件件 + mask 文件件（及 mask_image 别名）+ 标量字段降级
        body = captured["content"]
        assert body.count(b'name="image[]"') == 2
        assert b'name="mask"' in body
        assert b'name="mask_image"' in body
        assert body.count(b"mask-only-bytes") == 2
        assert body.count(b'filename="mask.png"') == 2
        assert b"fake-png-bytes" in body
        assert b'name="prompt"' in body
        assert b'"a cat"' not in body  # 标量进表单不再是 JSON 串引号包裹

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        assert rows[0].image_count == 1
        assert rows[0].cost == Decimal("0.1")
        # 落账快照只记客户端原始入参，不写入转发侧追加的别名
        raw_block = app.state.proxy.logger._store.get(rows[0].request_ref)
        assert b"mask_image" not in raw_block

    async def test_unsupported_refs_rejected_400(self, edits_client):
        """HTTPS URL 与 file_id 引用不支持：400 中文说明（网关不代理外链、
        Files API 未建）。"""
        c, db, redis, app = edits_client
        for bad_images in (
            [{"image_url": "https://example.com/x.png"}],
            [{"file_id": "file-abc123"}],
            "https://example.com/x.png",
            [{"image_url": "data:image/png,not-base64"}],
            [{"image_url": "data:image/png;base64,!!!"}],
        ):
            resp = await c.post(
                "/v1/images/edits",
                json={"model": "m1", "prompt": "a cat", "images": bad_images},
                headers=AUTH,
            )
            assert resp.status_code == 400, bad_images
            err = resp.json()["error"]
            assert err["code"] in ("unsupported_image_ref", "invalid_base64")
            assert err["message"]  # 中文说明非空

    async def test_no_images_400(self, edits_client):
        c, db, redis, app = edits_client
        resp = await c.post(
            "/v1/images/edits",
            json={"model": "m1", "prompt": "a cat"},
            headers=AUTH,
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "missing_images"


class TestImagesEditsMaskAlias:
    """图片编辑遮罩字段兼容：保留 mask，并追加同内容 mask_image 文件件。"""

    @pytest.fixture
    async def edits_capture(self, monkeypatch):
        async for c, db, _, app in _proxy_app_client([OPENAI_IMAGES_EDITS]):
            db.all(Route)[0].image_tiers = [{"until_edge": 1024, "price": "0.1"}]
            captured: dict = {}

            def handler(request: httpx.Request) -> httpx.Response:
                captured["content"] = request.content
                return httpx.Response(200, json={"created": 1700000000, "data": [{"b64_json": _IMAGE_PNG}]})

            fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
            monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)
            yield c, captured

    async def test_multipart_mask_forwarded_as_mask_image_alias(self, edits_capture):
        c, captured = edits_capture
        mask = b"MASK-BYTE-MARKER-001"
        resp = await c.post(
            "/v1/images/edits",
            data={"model": "m1", "prompt": "a cat"},
            files={
                "image": ("a.png", b"fake-png", "image/png"),
                "mask": ("mask.webp", mask, "image/webp"),
            },
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = captured["content"]
        assert body.count(b'name="mask"') == 1
        assert body.count(b'name="mask_image"') == 1
        assert body.count(mask) == 2
        assert body.count(b'filename="mask.webp"') == 2
        assert body.count(b"Content-Type: image/webp") == 2

    async def test_existing_mask_image_not_duplicated(self, edits_capture):
        c, captured = edits_capture
        resp = await c.post(
            "/v1/images/edits",
            data={"model": "m1", "prompt": "a cat"},
            files={
                "image": ("a.png", b"fake-png", "image/png"),
                "mask": ("mask.png", b"MASK", "image/png"),
                "mask_image": ("mask.png", b"MASK", "image/png"),
            },
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = captured["content"]
        assert body.count(b'name="mask"') == 1
        assert body.count(b'name="mask_image"') == 1

    async def test_no_mask_keeps_forwarded_form_unchanged(self, edits_capture):
        c, captured = edits_capture
        resp = await c.post(
            "/v1/images/edits",
            data={"model": "m1", "prompt": "a cat"},
            files={"image": ("a.png", b"fake-png", "image/png")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert b'name="mask_image"' not in captured["content"]


class TestUnhandledFallback:
    """未捕获异常兜底：结构化 500 + 请求 ID（不再纯文本无号）。"""

    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_CHAT]):
            yield value

    async def test_unhandled_exception_gets_request_id(self, client, monkeypatch):
        c, db, redis, app = client
        # 在准入深处埋一个未捕获异常（estimate_prompt_tokens 在限流/预扣之前）
        import llmpod.apps.proxyserver.inference_handler as ih

        def _boom(*a, **k):
            raise RuntimeError("unexpected boom")

        monkeypatch.setattr(ih, "estimate_prompt_tokens", _boom)
        resp = await c.post(
            "/v1/chat/completions",
            json={"model": "m1", "messages": [{"role": "user", "content": "hi"}]},
            headers=AUTH,
        )
        assert resp.status_code == 500
        rid = resp.headers.get("x-request-id")
        assert rid
        err = resp.json()["error"]
        assert err["code"] == "internal_error"
        assert err["request_id"] == rid


class TestSttPreciseSeconds:
    """WAV/FLAC 头部精确时长：折秒不再按 16KB/s 字节口径高估。"""

    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_AUDIO_TRANSCRIPTIONS]):
            yield value

    async def test_wav_duration_from_header(self, client, monkeypatch, tmp_path):
        import struct

        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.stt_price_per_second = Decimal("0.01")
        # 16kHz 16bit mono（byte_rate 32000）、1.0 秒 = 32000 字节 data
        wav = b"RIFF" + struct.pack("<I", 36 + 32000) + b"WAVE"
        wav += b"fmt " + struct.pack("<I", 16) + struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16)
        wav += b"data" + struct.pack("<I", 32000) + b"\x00" * 32000

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="hello world")

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_transcriptions_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/audio/transcriptions",
            data={"model": "m1", "response_format": "text"},
            files={"file": ("a.wav", wav, "audio/wav")},
            headers=AUTH,
        )
        assert resp.status_code == 200
        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        # 32000 字节按字节折算是 2.0 秒（高估一倍）；头部精确时长 1.0 秒
        assert row.stt_seconds == Decimal("1.000")
        assert row.cost == Decimal("0.01")


class TestVoicesCreateJSON:
    """voices 注册的 JSON 形态（官方 type=prompt 文字建声）：字段降级为表单
    转发上游，引擎裁决能力（网关不替引擎判断 prompt 建声是否支持）。"""

    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_AUDIO_SPEECH]):
            yield value

    async def test_json_prompt_form_forwards_as_form(self, client, monkeypatch):
        c, db, redis, app = client
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, json={"success": True})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        from llmpod.apps.proxyserver import voices_api

        monkeypatch.setattr(voices_api, "get_shared_client", lambda: fake_client)

        resp = await c.post(
            "/v1/audio/voices",
            json={"model": "m1", "name": "designer", "type": "prompt", "prompt": "低沉缓慢的男声"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.json()["name"] == "designer"
        # 无文件件注册退化 urlencoded（上游 FastAPI Form 两形态都解析，已拍板）
        from urllib.parse import unquote

        content = unquote(captured["content"].decode("latin-1"))
        # prompt/type 等字段透传上游；name 换引擎名、consent 代填（与 multipart 同口径）
        assert "低沉缓慢的男声" in content
        assert "designer" not in content
        assert "t0k1" in content

        from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

        rows = [r for r in db.all(VoiceMapping) if r.api_key_id == 1]
        assert len(rows) == 1
        assert rows[0].display_name == "designer"

    async def test_json_missing_model_400(self, client):
        c, db, redis, app = client
        resp = await c.post(
            "/v1/audio/voices",
            json={"name": "x", "type": "prompt", "prompt": "a voice"},
            headers=AUTH,
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "missing_model"

    async def test_json_non_scalar_field_400(self, client):
        c, db, redis, app = client
        resp = await c.post(
            "/v1/audio/voices",
            json={"model": "m1", "name": "x", "nested": {"a": 1}},
            headers=AUTH,
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "invalid_form"


class TestImagesSSEDegraded:
    """stream=true 但上游不理会、回了整体 JSON：整读透传真实 content-type，
    不吐空流，按实际交付张数计费。"""

    @pytest.fixture
    async def client(self):
        async for value in _proxy_app_client([OPENAI_IMAGES_GENERATIONS]):
            yield value

    async def test_non_sse_upstream_response_passed_through(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]

        def handler(request: httpx.Request) -> httpx.Response:
            # 上游不认 stream，正常回 JSON
            return httpx.Response(
                200,
                json={"created": 1700000000, "data": [{"b64_json": _IMAGE_PNG}]},
            )

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/generations",
            json={"model": "m1", "prompt": "a cat", "stream": True, "n": 1, "size": "1024x1024"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.json()["data"][0]["b64_json"] == _IMAGE_PNG

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        assert rows[0].status == "success"
        assert rows[0].image_count == 1


class TestImagesEditsURLRef:
    """远程 URL 引用透传：部署开关（默认关）+ 域名白名单；开时转引擎表单
    url/url[] 字段由引擎取图（vLLM-Omni 原生支持），网关不代下载。"""

    @pytest.fixture
    async def edits_client(self):
        async for value in _proxy_app_client([OPENAI_IMAGES_EDITS]):
            yield value

    @staticmethod
    def _enabled(monkeypatch, allowlist: str = ""):
        from llmpod.config.settings import settings

        monkeypatch.setattr(settings, "images_url_reference_enabled", True)
        monkeypatch.setattr(settings, "images_url_allowlist", allowlist)

    @pytest.mark.parametrize("key", ["url", "url[]"])
    async def test_url_policy_covers_native_form_and_json_collisions(self, edits_client, monkeypatch, key):
        c, *_ = edits_client
        monkeypatch.setattr(app_mod, "get_images_client", lambda *_: pytest.fail("unexpected upstream request"))
        path = "/v1/images/edits"
        files = {"image": ("a.png", b"sample", "image/png")}
        allowed = "https://cdn.example.com/a.png"
        denied = "https://other.test/b.png"
        resp = await c.post(path, data={"model": "m1", key: allowed}, files=files, headers=AUTH)
        assert resp.status_code == 400
        self._enabled(monkeypatch, "example.com")
        for ref in (denied, "https://[", "not a URL"):
            resp = await c.post(path, data={"model": "m1", key: ref}, files=files, headers=AUTH)
            assert resp.status_code == 400
            assert resp.json()["error"]["code"] == "unsupported_image_ref"
        resp = await c.post(path, json={"model": "m1", "images": [allowed], key: denied}, headers=AUTH)
        assert resp.status_code == 400
        resp = await c.post(path, data={"model": "m1", "url[]": [allowed, denied]}, files=files, headers=AUTH)
        assert resp.status_code == 400

    async def test_allowlisted_native_form(self, edits_client, monkeypatch):
        c, *_ = edits_client
        self._enabled(monkeypatch, "example.com")

        def handler(request):
            assert b"https://cdn.example.com/a.png" in request.content
            return httpx.Response(200, json={"data": [{"b64_json": _IMAGE_PNG}]})

        async with AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_images_client", lambda *_: upstream)
            resp = await c.post(
                "/v1/images/edits",
                data={"model": "m1", "url[]": "https://cdn.example.com/a.png"},
                files={"image": ("a.png", b"png", "image/png")},
                headers=AUTH,
            )
        assert resp.status_code == 200

    async def test_url_rejected_when_disabled(self, edits_client):
        """默认关：URL 引用 400，指明部署开关与替代形态。"""
        c, db, redis, app = edits_client
        resp = await c.post(
            "/v1/images/edits",
            json={"model": "m1", "prompt": "a cat", "images": [{"image_url": "https://cdn.example.com/a.png"}]},
            headers=AUTH,
        )
        assert resp.status_code == 400
        err = resp.json()["error"]
        assert err["code"] == "unsupported_image_ref"
        assert "images_url_reference_enabled" in err["message"]

    async def test_url_passed_through_when_enabled(self, edits_client, monkeypatch, tmp_path):
        c, db, redis, app = edits_client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]
        self._enabled(monkeypatch)
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, json={"created": 1700000000, "data": [{"b64_json": _IMAGE_PNG}]})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/edits",
            json={
                "model": "m1",
                "prompt": "a cat",
                # 对象与裸字符串两种引用形态混排
                "images": [{"image_url": "https://cdn.example.com/a.png"}, "https://cdn.example.com/b.png"],
                "n": 1,
                "size": "1024x1024",
            },
            headers=AUTH,
        )
        assert resp.status_code == 200
        # URL-only 引用无文件件 → 表单路径退化 urlencoded（FastAPI 引擎两种
        # 编码都解析，voices 注册同款拍板）；解码后校验字段与取值
        from urllib.parse import unquote

        body = unquote(captured["content"].decode("latin-1"))
        assert body.count("url[]=") == 2
        assert "https://cdn.example.com/a.png" in body
        assert "https://cdn.example.com/b.png" in body

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        assert rows[0].image_count == 1  # 计费不受引用形态影响

    async def test_single_image_key_maps_to_plain_url_field(self, edits_client, monkeypatch):
        """image 裸字符串（单值语义）→ url 字段（不带方括号）。"""
        c, db, redis, app = edits_client
        self._enabled(monkeypatch)
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, json={"created": 1, "data": [{"b64_json": _IMAGE_PNG}]})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/edits",
            json={"model": "m1", "prompt": "a cat", "image": "https://cdn.example.com/one.png"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        from urllib.parse import unquote

        body = unquote(captured["content"].decode("latin-1"))
        assert "url=https://cdn.example.com/one.png" in body
        assert "url[]=" not in body

    async def test_allowlist_blocks_unlisted_host(self, edits_client, monkeypatch):
        """白名单后缀匹配是整词或点分：evil-example.com 不得借 example.com 过闸。"""
        c, db, redis, app = edits_client
        self._enabled(monkeypatch, allowlist="example.com")
        for bad in ("https://evil-example.com/a.png", "https://cdn.example.org/a.png"):
            resp = await c.post(
                "/v1/images/edits",
                json={"model": "m1", "prompt": "a cat", "images": [bad]},
                headers=AUTH,
            )
            assert resp.status_code == 400, bad
            assert resp.json()["error"]["code"] == "unsupported_image_ref"
        # 域本身与子域都放行
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, json={"created": 1, "data": [{"b64_json": _IMAGE_PNG}]})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)
        for good in ("https://example.com/a.png", "https://www.example.com/a.png"):
            resp = await c.post(
                "/v1/images/edits",
                json={"model": "m1", "prompt": "a cat", "images": [good]},
                headers=AUTH,
            )
            assert resp.status_code == 200, good

    async def test_mixed_data_url_and_remote_url(self, edits_client, monkeypatch):
        """同一数组里 data URL 与远程 URL 混排：文件件与 url[] 字段并存
        （引擎侧先收文件件再收 URL，跨组次序不保——混合引用的主图建议用
        data URL，此处只验形态正确）。"""
        c, db, redis, app = edits_client
        self._enabled(monkeypatch)
        import base64

        png_b64 = base64.b64encode(b"fake-png").decode()
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["content"] = request.content
            return httpx.Response(200, json={"created": 1, "data": [{"b64_json": _IMAGE_PNG}]})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/edits",
            json={
                "model": "m1",
                "prompt": "a cat",
                "images": [f"data:image/png;base64,{png_b64}", "https://cdn.example.com/b.png"],
            },
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = captured["content"]
        assert b'name="image[]"' in body
        assert b"fake-png" in body
        assert b'name="url[]"' in body

    async def test_mask_url_always_rejected(self, edits_client, monkeypatch):
        """mask 无引擎侧 URL 形态（编辑端点 mask 只收文件件）：开关开着也拒。"""
        c, db, redis, app = edits_client
        self._enabled(monkeypatch)
        resp = await c.post(
            "/v1/images/edits",
            json={
                "model": "m1",
                "prompt": "a cat",
                "images": [{"image_url": f"data:image/png;base64,{__import__('base64').b64encode(b'x').decode()}"}],
                "mask": "https://cdn.example.com/mask.png",
            },
            headers=AUTH,
        )
        assert resp.status_code == 400
        err = resp.json()["error"]
        assert err["code"] == "unsupported_image_ref"
        assert "mask" in err["message"]

    async def test_url_only_request_without_files_bills(self, edits_client, monkeypatch, tmp_path):
        """只有远程 URL 引用（无文件件）不是 missing_images：照常计费结算。"""
        c, db, redis, app = edits_client
        _attach_logger(app, db, tmp_path)
        db_route = db.all(Route)[0]
        db_route.image_tiers = [{"until_edge": 1024, "price": "0.1"}]
        self._enabled(monkeypatch)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"created": 1, "data": [{"b64_json": _IMAGE_PNG}]})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_images_client", lambda *a, **k: fake_client)

        resp = await c.post(
            "/v1/images/edits",
            json={"model": "m1", "prompt": "a cat", "images": ["https://cdn.example.com/a.png"], "n": 2},
            headers=AUTH,
        )
        assert resp.status_code == 200
        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        assert rows[0].image_count == 1
        assert rows[0].cost == Decimal("0.1")


@pytest.mark.parametrize(
    "extra",
    [
        {"ref_audio": "file:///example.wav"},
        {"ref_audio_2": ["data:audio/wav;base64,AA==", " FiLe:/example.wav"]},
        {"references": [{"audio_path": "https://example.test/voice"}, {"audio_path": "file:///example.wav"}]},
    ],
)
async def test_speech_rejects_local_audio_before_forwarding(monkeypatch, billed_audio, extra):
    c, _, _, _, held = billed_audio
    monkeypatch.setattr(app_mod, "get_speech_client", lambda *_: pytest.fail("unexpected upstream call"))
    resp = await c.post("/v1/audio/speech", json={"model": "m1", "input": "hi", **extra}, headers=AUTH)
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_audio_ref"
    held.settle.assert_not_awaited()
