"""/v1/responses 路由契约集成测试（stub 驱动：FakeSession 配置态 + MockTransport 协议桩）。

HTTP 层验证：路由注册进 app、鉴权 401、模型 404、无 responses 端点 503（OpenAI
错误体）、非流式转发成功（model 回写别名 + 落账 usage 归一）、流式 SSE 事件透传
+ 终态 usage 落账。事件帧形状取自真机实测（vLLM 0.34.0）。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from _fakes import FakeRedis, ProxySession

import llmpod.apps.proxyserver.routes.inference as app_mod
from llmpod.apps.proxyserver.app import create_proxy_app
from llmpod.config.operations import OPENAI_CHAT, OPENAI_RESPONSES
from llmpod.models import ApiKey, ModelEndpoint, RequestLog, Route, RouteBinding


def _hash(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()


def _seeded_db(protocol: str, path: str, operations: list[str]) -> ProxySession:
    """配置态：路由 m1(published, 1 端点) + Key sk-live123。protocol/path/operations 决定端点行形态。"""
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
            protocol=protocol,
            api_base="http://engine.test",
            path=path,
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


async def _proxy_app_client(protocol: str, path: str, operations: list[str]):
    """按端点协议形态建 app + client（FakeSession 配置态 + 内存 Redis 桩）。"""
    app = create_proxy_app()
    db = _seeded_db(protocol=protocol, path=path, operations=operations)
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

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c, db, redis, app

    app.dependency_overrides.clear()


@pytest.fixture
async def client():
    """responses 面承接形态的 app + client（openai 族行声明承接 openai.responses）。"""
    async for value in _proxy_app_client("openai", "/v1/responses", [OPENAI_RESPONSES]):
        yield value


@pytest.fixture
async def chat_only_client():
    """openai 族端点即使 operations 只声明 chat，也按协议族承接 responses 请求。"""
    async for value in _proxy_app_client("openai", "/v1/chat/completions", [OPENAI_CHAT]):
        yield value


AUTH = {"Authorization": "Bearer sk-live123"}

_BODY = {"model": "m1", "input": "hi", "store": False}


def _responses_upstream_ok(stream: bool = False):
    """mock 上游：非流式返回完整 response 对象；流式返回真机实测形状的事件序列。"""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "internal-m1"  # 请求侧已换内部名
        if not stream:
            return httpx.Response(
                200,
                json={
                    "id": "resp_1",
                    "object": "response",
                    "model": "internal-m1",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "ok"}],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "input_tokens_details": {"cached_tokens": 40},
                        "output_tokens": 5,
                        "output_tokens_details": {"reasoning_tokens": 3},
                        "total_tokens": 105,
                    },
                },
            )
        frames = [
            {
                "type": "response.created",
                "response": {"id": "resp_s", "model": "internal-m1", "status": "in_progress", "usage": None},
            },
            {"type": "response.reasoning_text.delta", "item_id": "rs_1", "delta": "思考"},
            {"type": "response.output_text.delta", "item_id": "msg_1", "delta": "ok"},
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_s",
                    "model": "internal-m1",
                    "status": "completed",
                    "usage": {
                        "input_tokens": 100,
                        "input_tokens_details": {"cached_tokens": 40},
                        "output_tokens": 5,
                        "output_tokens_details": {"reasoning_tokens": 3},
                        "total_tokens": 105,
                    },
                },
            },
        ]
        wire = b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in frames)
        return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

    return handler


def _responses_upstream_interrupted():
    """mock 上游：吐两帧后 EOF（无终态事件）——断流场景。"""

    def handler(request: httpx.Request) -> httpx.Response:
        frames = [
            {
                "type": "response.created",
                "response": {"id": "resp_x", "model": "internal-m1", "status": "in_progress", "usage": None},
            },
            {"type": "response.output_text.delta", "item_id": "msg_1", "delta": "partial answer"},
        ]
        wire = b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in frames)
        return httpx.Response(200, content=wire, headers={"content-type": "text/event-stream"})

    return handler


def _attach_logger(app, db, tmp_path):
    from llmpod.apps.proxyserver.bodystore import LocalFileBodyStore
    from llmpod.apps.proxyserver.request_logger import RequestLogger

    app.state.proxy.logger = RequestLogger(
        db_factory=None,
        store=LocalFileBodyStore(root=tmp_path),
        snapshot_enabled=lambda: True,
    )
    app.state.proxy.log_db = db


class TestResponsesRouteContract:
    async def test_route_registered_and_authenticated(self, client):
        c, *_ = client
        resp = await c.post("/v1/responses", json=_BODY, headers={"Authorization": "Bearer sk-nope"})
        assert resp.status_code == 401
        assert resp.json()["error"]["type"] == "invalid_request_error"

    async def test_unknown_model_404(self, client):
        c, *_ = client
        resp = await c.post("/v1/responses", json={"model": "nope", "input": "hi"}, headers=AUTH)
        assert resp.status_code == 404

    async def test_chat_only_fixture_is_not_filtered(self, chat_only_client, monkeypatch):
        """operations 只有 chat 的 openai 端点仍会收到 responses 请求（不按操作面过滤）。"""
        c, db, _, app = chat_only_client

        def handler(request):
            assert request.url.path == "/v1/responses"
            return httpx.Response(
                200,
                json={
                    "id": "resp_1",
                    "object": "response",
                    "created_at": 1,
                    "model": "internal-m1",
                    "status": "completed",
                    "output": [],
                    "usage": None,
                },
            )

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_responses_client", lambda *a, **k: fake_client)
        resp = await c.post("/v1/responses", json=_BODY, headers=AUTH)
        assert resp.status_code == 200
        assert resp.json()["model"] == "m1"

    async def test_no_responses_endpoint_503(self, client, monkeypatch):
        """路由只有非 openai 协议端点时，responses 请求 503（无同协议候选）。"""
        c, db, *_ = client
        row = db.all(ModelEndpoint)[0]
        row.protocol = "anthropic"
        row.operations = []
        monkeypatch.setattr(app_mod, "get_responses_client", lambda *_: pytest.fail("unexpected upstream"))
        resp = await c.post("/v1/responses", json=_BODY, headers=AUTH)
        assert resp.status_code == 503
        body = resp.json()
        assert body["error"]["code"] == "no_available_endpoint"

    async def test_nonstream_forward_and_log(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_responses_upstream_ok()), timeout=10)
        monkeypatch.setattr(app_mod, "get_responses_client", lambda *a, **k: fake_client)

        resp = await c.post("/v1/responses", json={**_BODY, "stream": False}, headers=AUTH)
        assert resp.status_code == 200
        body = resp.json()
        assert body["model"] == "m1"  # model 回写别名
        assert body["status"] == "completed"

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.operation == "openai.responses"
        assert row.protocol == "openai"
        assert row.prompt_tokens == 100  # input_tokens（含 cached，不求和）
        assert row.completion_tokens == 5
        assert row.total_tokens == 105
        assert row.cached_tokens == 40
        assert row.reasoning_tokens == 3  # 明细列回填
        assert row.status == "success"
        assert row.finish_reason == "stop"

    async def test_stream_forward_and_settle(self, client, monkeypatch, tmp_path):
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_responses_upstream_ok(stream=True)), timeout=10)
        monkeypatch.setattr(app_mod, "get_responses_client", lambda *a, **k: fake_client)

        resp = await c.post("/v1/responses", json={**_BODY, "stream": True}, headers=AUTH)
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        text = (await resp.aread()).decode()
        assert text.startswith("event: response.created\n")
        # model 回写别名（response 对象内）
        created = json.loads(text.split("data: ", 1)[1].split("\n\n")[0])
        assert created["response"]["model"] == "m1"
        assert "event: response.completed" in text  # 终态事件透传
        assert "[DONE]" not in text  # 无 [DONE] 尾哨兵

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "success"
        assert row.prompt_tokens == 100
        assert row.completion_tokens == 5
        assert row.reasoning_tokens == 3
        assert row.finish_reason == "stop"
        assert row.ttft_ms is not None  # 流式首帧延迟有值

    async def test_upstream_error_passthrough(self, client, monkeypatch):
        """上游 4xx 原样透传状态码与错误体（OpenAI 封套）。"""
        c, *_ = client

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "rate limited", "type": "rate_limit_error"}})

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10)
        monkeypatch.setattr(app_mod, "get_responses_client", lambda *a, **k: fake_client)

        resp = await c.post("/v1/responses", json=_BODY, headers=AUTH)
        assert resp.status_code == 429
        assert resp.json()["error"]["type"] == "rate_limit_error"

    async def test_invalid_body_400(self, client):
        c, *_ = client
        resp = await c.post("/v1/responses", content=b"not-json", headers={"content-type": "application/json", **AUTH})
        assert resp.status_code == 400

    async def test_stream_eof_without_terminal_marks_interrupted(self, client, monkeypatch, tmp_path):
        """EOF 无终态事件（无 [DONE] 协议的断流判定）→ interrupted + usage 按已交付内容估算。"""
        c, db, redis, app = client
        _attach_logger(app, db, tmp_path)

        fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_responses_upstream_interrupted()), timeout=10)
        monkeypatch.setattr(app_mod, "get_responses_client", lambda *a, **k: fake_client)

        resp = await c.post("/v1/responses", json={**_BODY, "stream": True}, headers=AUTH)
        assert resp.status_code == 200
        await resp.aread()  # 消费完流（EOF 即断）

        await asyncio.sleep(0.05)
        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "interrupted"
        assert row.usage_estimated is True  # token 是估算值（可事后对账的标记）
        assert row.completion_tokens > 0  # 按已交付文本估算（"partial answer"）
        assert row.prompt_tokens > 0  # 输入侧按请求体估算
        assert row.finish_reason is None  # 没收到终态事件

    async def test_empty_eof_does_not_estimate_input_cost(self, client, monkeypatch, tmp_path):
        c, db, _, app = client
        _attach_logger(app, db, tmp_path)

        def handler(request):
            return httpx.Response(200, content=b"", headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            monkeypatch.setattr(app_mod, "get_responses_client", lambda *_: upstream)
            resp = await c.post("/v1/responses", json={**_BODY, "stream": True}, headers=AUTH)
            assert resp.status_code == 200
            assert not resp.content
        await asyncio.gather(*app.state.proxy.log_tasks)
        (row,) = db.all(RequestLog)
        assert row.status == "interrupted" and not row.usage_estimated
        assert not row.prompt_tokens and not row.completion_tokens and not row.cost
        assert not app.state.proxy.selector.health.active
