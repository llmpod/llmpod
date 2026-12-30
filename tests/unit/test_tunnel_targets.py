"""本地端点的寻址、音色可见性与解绑后的删除操作。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from llmpod.apps.proxyserver import voices_api
from llmpod.apps.proxyserver.data_tunnel import DataTunnels, Probe
from llmpod.apps.proxyserver.snapshot import EngineTarget, RouteTarget, engine_targets
from llmpod.config.settings import Settings
from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
from llmpod.apps.manager.deployment.models import Instance
from llmpod.models import ModelEndpoint, Node
from llmpod.tunnel.h2_session import TunnelBusy, Unavailable
from tests.integration._fakes import FakeSession
from tests.unit._minidb import MiniDB


async def test_legacy_address_requires_matching_direct_head():
    db = MiniDB()
    db.preload(Node(id="direct", network_mode="direct"), Node(id="tunnel", network_mode="tunnel"))
    endpoints = []
    for index, (node, rank, deployment, engine) in enumerate(
        [
            ("direct", 0, "d", None),
            ("tunnel", 0, "d", None),
            ("direct", 1, "d", None),
            ("direct", 0, "other", None),
            ("direct", 0, "d", "new-engine"),
        ],
        start=1,
    ):
        db.preload(
            Instance(
                instance_id=str(index),
                deployment_id=deployment,
                assigned_node=node,
                rank=rank,
                model_deployment_instance_id=engine,
            )
        )
        endpoints.append(
            ModelEndpoint(
                id=index, instance_id=str(index), deployment_id="d", engine_type="vllm", api_base="http://engine/v1"
            )
        )

    async def execute(stmt):
        return (await db.execute(stmt)).all()

    result = await engine_targets(SimpleNamespace(execute=execute), endpoints)
    assert result == {1: EngineTarget("direct", "1", "direct", "http://engine/v1", "/health")}


async def test_voice_list_and_registration_skip_failed_direct_target(monkeypatch):
    db = FakeSession()
    db.preload(
        VoiceMapping(
            id=1,
            api_key_id=3,
            endpoint_id=5,
            deployment_id="d",
            engine_name="t1k3abc123",
            display_name="demo",
            platform_id="voice_demo",
        )
    )
    hub = DataTunnels(Settings(_env_file=None))
    engine = EngineTarget("node", "head", "direct", "http://engine/v1", "/health")
    hub.probes[engine] = Probe(None, False)
    target = RouteTarget(5, "d", engine.base, None, "speech", "vllm", 1, 1, engine=engine)
    entry = SimpleNamespace(targets=(target,))
    runtime = SimpleNamespace(tunnels=hub)
    monkeypatch.setattr(voices_api, "_admit", AsyncMock(return_value=(SimpleNamespace(key_id=3), entry)))
    catalog = AsyncMock(return_value=(["preset"], None))
    monkeypatch.setattr(voices_api, "_fetch_voices", catalog)
    request = SimpleNamespace(query_params={"model": "tts"})
    assert voices_api._speech_capable_target(entry, runtime) is None
    response = await voices_api.handle_voice_list(runtime, request, db, None)
    assert json.loads(response.body) == {"voices": [], "uploaded_voices": []}
    catalog.assert_not_awaited()


@pytest.mark.parametrize("case", ["bound", "unbound", "failed", "reconnected", "busy"])
async def test_voice_delete_checks_original_instance_without_restoring_routing(monkeypatch, case):
    db = FakeSession()
    row = db.preload(
        VoiceMapping(
            id=1,
            api_key_id=3,
            endpoint_id=5,
            deployment_id="d",
            engine_name="t1k3abc123",
            display_name="demo",
            platform_id="voice_demo",
        )
    )
    engine = EngineTarget("node", "head", "tunnel", "http://engine/v1", "/health")
    db.preload(ModelEndpoint(id=5, deployment_id="d", api_base=engine.base))
    monkeypatch.setattr(voices_api, "engine_targets", AsyncMock(return_value={5: engine}))
    monkeypatch.setattr(voices_api, "authenticate_http", AsyncMock(return_value=SimpleNamespace(key_id=3, tenant_id=1)))
    monkeypatch.setattr(voices_api, "get_shared_client", lambda: SimpleNamespace(timeout=2))
    monkeypatch.setattr(voices_api, "maintenance_reject", lambda *_: None)
    hub = DataTunnels(Settings(_env_file=None))
    runtime = SimpleNamespace(tunnels=hub, get_or_build=AsyncMock(return_value=SimpleNamespace(maintenance=None)))
    calls = []

    async def send(request, instance_id, *, probe=False):
        calls.append((request.method, request.url.path, instance_id, probe))
        if case == "busy":
            raise TunnelBusy("full")
        if case == "reconnected":
            hub.sessions["node"] = SimpleNamespace(ready=session.ready, draining=False, request=send)
        return httpx.Response(503 if case == "failed" else 200, json={"success": True})

    session = hub.sessions["node"] = SimpleNamespace(ready=asyncio.Event(), draining=False, request=send)
    session.ready.set()
    hub.targets.add(engine)
    hub.probes[engine] = Probe(session, True)
    if case != "bound":
        hub.update([], replace=True)
    response = await voices_api.handle_voice_delete(runtime, None, db, None, row.platform_id)
    expected = [] if case == "bound" else [("GET", "/health", "head", True)]
    if case in ("bound", "unbound"):
        expected.append(("DELETE", "/v1/audio/voices/t1k3abc123", "head", False))
        assert response.status_code == 200 and not db.all(VoiceMapping)
    else:
        assert response.status_code == (503 if case == "busy" else 502)
        assert db.all(VoiceMapping) == [row]
    assert calls == expected
    if case != "bound":
        assert not hub.available(engine)
        assert not hub.targets and not hub.probes and not hub.pending


async def test_unbound_deletes_share_one_probe_and_keep_inference_disabled():
    hub = DataTunnels(Settings(_env_file=None))
    target = EngineTarget("node", "head", "tunnel", "http://engine/v1", "/health")
    checked = asyncio.Event()
    resume = asyncio.Event()
    calls = []

    async def send(request, instance_id, *, probe=False):
        calls.append(request.method)
        if probe:
            checked.set()
            await resume.wait()
        return httpx.Response(200, json={"success": True})

    session = hub.sessions["node"] = SimpleNamespace(ready=asyncio.Event(), draining=False, request=send)
    session.ready.set()
    # 模拟周期探测刚排队就解绑，旧任务的完成回调不能误删新探测。
    hub.targets.add(target)
    hub._start_probe(target, Probe(session, True), None)
    hub.update([], replace=True)
    async with hub.voice_delete_client(target, 2) as client:
        first = asyncio.create_task(client.delete(target.base + "/audio/voices/a"))
        await asyncio.wait_for(checked.wait(), 1)
        second = asyncio.create_task(client.delete(target.base + "/audio/voices/b"))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        resume.set()
        assert (await second).status_code == 200
        with pytest.raises(Unavailable):
            await client.post(target.base + "/chat/completions")
    assert calls == ["GET", "DELETE"]
    assert not hub.targets and not hub.probes and not hub.pending


@pytest.mark.parametrize("cancel", [False, True])
async def test_only_temporary_voice_client_is_closed(monkeypatch, cancel):
    shared = httpx.AsyncClient()
    hub = DataTunnels(Settings(_env_file=None))
    monkeypatch.setattr(voices_api, "get_shared_client", lambda: shared)
    runtime = SimpleNamespace(tunnels=hub)
    target = EngineTarget("node", "head", "tunnel", "http://engine/v1", "/health")
    try:
        async with voices_api._voice_client(runtime, None) as direct:
            assert direct is shared
        try:
            async with voices_api._voice_client(runtime, target) as tunnel:
                assert not tunnel.is_closed
                if cancel:
                    raise asyncio.CancelledError
        except asyncio.CancelledError:
            assert cancel
        assert tunnel.is_closed
        assert not shared.is_closed
    finally:
        await shared.aclose()
