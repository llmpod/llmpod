"""推理 POST 的延迟会话，在真实 FastAPI 依赖边界核验打开与关闭。"""

import asyncio
import hashlib
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from _fakes import FakeRedis, FakeSession

from llmpod.apps.proxyserver.app import create_proxy_app
from llmpod.apps.proxyserver.routes import inference
from llmpod.apps.proxyserver.snapshot import ConfigSnapshot, RouteEntry, RouteTarget
from llmpod.db import pg
from llmpod.models import ApiKey, Tenant

_CHAT = "/v1/chat/completions"
_BODY = {"model": "alias", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture
async def gateway(monkeypatch):
    app = create_proxy_app()
    target = RouteTarget(1, None, "http://engine.test", None, "internal", "vllm", 1, 1)
    route = RouteEntry(1, "alias", "published", None, None, targets=(target,))
    app.state.proxy._snapshot = ConfigSnapshot(1, {"alias": route})
    redis = FakeRedis()

    async def get_redis():
        return redis

    app.dependency_overrides[inference.inference_redis] = get_redis
    session = FakeSession()
    key = session.preload(
        ApiKey(
            id=1,
            key_hash=hashlib.sha256(b"sk-test").hexdigest(),
            status="active",
            allowed_models=[],
            model_token_quotas={},
        )
    )
    session.rollback = AsyncMock(wraps=session.rollback)
    factory = Mock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(pg, "AsyncSessionLocal", factory)

    def upstream(request):
        # 即使冷请求要查库，预扣和推理时也不应占用准入查询的连接。
        session.rollback.assert_awaited_once()
        return httpx.Response(200, json={"model": "internal", "choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as engine:
        monkeypatch.setattr(inference, "get_openai_client", lambda *args: engine)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer sk-test"},
        ) as client:
            yield client, factory, session, key


async def test_auth_cache_hit_does_not_create_another_session(gateway):
    client, factory, _, _ = gateway
    for _ in range(2):
        response = await client.post(_CHAT, json=_BODY)
        assert response.status_code == 200
        assert response.json()["model"] == "alias"
    factory.assert_called_once()
    factory.return_value.__aexit__.assert_awaited_once_with(None, None, None)


async def test_auth_and_tenant_snapshot_misses_share_one_session(gateway):
    client, factory, session, key = gateway
    key.tenant_id = 5
    session.preload(Tenant(id=5, status="active"))
    session.get = AsyncMock(wraps=session.get)
    assert (await client.post(_CHAT, json=_BODY)).status_code == 200
    session.get.assert_awaited_once_with(Tenant, 5)
    factory.assert_called_once()
    factory.return_value.__aexit__.assert_awaited_once_with(None, None, None)


async def test_query_error_rolls_back_and_closes(gateway):
    client, factory, session, _ = gateway
    session.execute = AsyncMock(side_effect=RuntimeError("unavailable"))
    assert (await client.post(_CHAT, json=_BODY)).status_code == 500
    session.rollback.assert_awaited_once()
    factory.return_value.__aexit__.assert_awaited_once()
    assert factory.return_value.__aexit__.await_args.args[0] is RuntimeError


async def test_cancelled_query_closes(gateway):
    client, factory, session, _ = gateway
    started = asyncio.Event()

    async def wait_for_query(statement):
        started.set()
        await asyncio.Future()

    session.execute = wait_for_query
    request = asyncio.create_task(client.post(_CHAT, json=_BODY))
    await asyncio.wait_for(started.wait(), timeout=2)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    factory.return_value.__aexit__.assert_awaited_once()
    assert factory.return_value.__aexit__.await_args.args[0] is asyncio.CancelledError
