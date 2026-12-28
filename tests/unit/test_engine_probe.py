"""Managed engine health checks, transport failures and recovery."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from llmpod.apps.proxyserver import data_tunnel
from llmpod.apps.proxyserver.data_tunnel import DataTunnels, Probe
from llmpod.apps.proxyserver.snapshot import EngineTarget
from llmpod.config.settings import Settings
from llmpod.tunnel.h2_session import TunnelBusy, TunnelDisconnected, Unavailable


@pytest.fixture
def direct():
    hub = DataTunnels(Settings(_env_file=None, engine_probe_interval=15, engine_probe_failures=3))
    target = EngineTarget("node", "engine", "direct", "http://key:secret@engine.test/v1?key=secret", "/health")
    hub.targets.add(target)
    state = hub.probes[target] = Probe(None, True)
    return hub, target, state


@pytest.mark.parametrize("status", [301, 307, 401, 403, 404, 405, 429, 501, 503])
async def test_restricted_or_busy_probe_does_not_suspend_or_forward_credentials(direct, status):
    hub, target, state = direct
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "http://other.test", "Retry-After": "60"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        auth=("name", "password"),
        cookies={"session": "secret"},
        follow_redirects=True,
    ) as client:
        for _ in range(4):
            await hub._probe(target, state, client)
    assert len(requests) == 4
    for request in requests:
        assert str(request.url) == "http://engine.test/health"
        assert "authorization" not in request.headers and "cookie" not in request.headers
    assert hub.available(target) and not hub.requires_validation(target)
    assert state.failure_scope == ("capacity" if status in (429, 503) else "unsupported")
    assert state.failures == 0 and state.last_success is None


@pytest.mark.parametrize(
    ("error", "scope"),
    [
        (TunnelBusy, "capacity"),
        (httpx.PoolTimeout, "capacity"),
        (Unavailable, "session"),
        (TunnelDisconnected, "session"),
        (TimeoutError, "engine"),
        (httpx.ReadTimeout, "engine"),
        (httpx.ConnectTimeout, "engine"),
    ],
)
async def test_capacity_session_and_timeout_failures_keep_normal_probe_interval(direct, error, scope):
    hub, target, state = direct

    def fail(request):
        raise error("unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        for _ in range(3):
            started = time.monotonic()
            await hub._probe(target, state, client)
            hub.suspect(target)
            assert state.due >= started + 13
    assert state.failure_scope == scope
    assert state.failures == (3 if scope == "engine" else 0)
    assert hub.available(target) is (scope != "engine")


async def test_refused_connections_use_quick_confirmation_then_recover_on_204(direct):
    hub, target, state = direct

    def respond(request):
        if state.failures < 3:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        for delay in (1, 2, 4):
            started = time.monotonic()
            await hub._probe(target, state, client)
            assert started + 0.9 * delay <= state.due <= time.monotonic() + 1.1 * delay
            assert hub.available(target) is (delay < 4)
        await hub._probe(target, state, client)
    assert state.recovered_at is not None and state.failures == 0 and hub.available(target)


def test_suspect_coalesces_reports_and_skips_external_engines(direct, monkeypatch):
    hub, target, state = direct
    clock = 10
    monkeypatch.setattr(data_tunnel, "time", SimpleNamespace(monotonic=lambda: clock))
    hub.succeeded(target)
    hub.suspect(None)
    assert not hub.requires_validation(None) and not hub.wake.is_set()
    hub.suspect(target)
    assert hub.wake.is_set() and state.due == clock
    hub.wake.clear()
    hub.succeeded(target)
    hub.suspect(target)
    assert not hub.wake.is_set() and state.due > clock
    clock += 4
    hub.suspect(target)
    assert hub.wake.is_set() and state.due == clock


async def test_discard_failure_if_inference_succeeded_during_probe(direct):
    hub, target, state = direct

    def respond(request):
        hub.succeeded(target)
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await hub._probe(target, state, client)
    assert state.failures == 0 and state.failure_scope is None and state.last_success is not None


async def test_validation_token_follows_probe_generation_until_success(direct):
    hub, target, state = direct
    state.healthy = False
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(404))) as client:
        await hub._probe(target, state, client)
        token = hub.validation_token(target)
        assert token is not None and hub.available(target)
        await hub._probe(target, state, client)
        assert hub.validation_token(target) == token
        replacement = hub.probes[target] = Probe(None, False)
        await hub._probe(target, replacement, client)
        assert hub.validation_token(target) not in (None, token)
    hub.succeeded(target)
    assert replacement.healthy and hub.validation_token(target) is None


async def test_detached_probe_never_runs_as_an_unbound_voice_probe(direct):
    hub, target, state = direct
    client = AsyncMock()
    task = hub._start_probe(target, state, client)
    hub.probes[target] = Probe(None, False)
    assert await task is None
    client.send.assert_not_awaited()


async def test_monitor_bounds_parallel_work_and_probes_remaining_targets(monkeypatch):
    monkeypatch.setattr(data_tunnel, "_MAX_PENDING_PROBES", 2)
    hub = DataTunnels(Settings(_env_file=None, engine_probe_interval=15))
    started = asyncio.Queue()
    release = asyncio.Event()

    async def send(request, instance_id, *, probe):
        started.put_nowait(instance_id)
        await release.wait()
        return httpx.Response(200)

    session = hub.sessions["node"] = SimpleNamespace(ready=asyncio.Event(), draining=False, request=send)
    session.ready.set()
    for name in ("a", "b", "c"):
        hub.targets.add(EngineTarget("node", name, "tunnel", "http://engine.test/v1", "/health"))
    monitor = asyncio.create_task(hub.run())
    try:
        async with asyncio.timeout(2):
            first = await started.get()
            second = await started.get()
            assert len(hub.pending) == 2 and started.empty()
            release.set()
            third = await started.get()
            assert {first, second, third} == {"a", "b", "c"}
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
    assert not hub.pending


async def test_restricted_probe_does_not_authorize_unbound_voice_delete():
    hub = DataTunnels(Settings(_env_file=None))
    target = EngineTarget("node", "engine", "tunnel", "http://engine.test/v1", "/health")
    session = SimpleNamespace(
        ready=asyncio.Event(), draining=False, request=AsyncMock(return_value=httpx.Response(404))
    )
    session.ready.set()
    hub.sessions["node"] = session
    with pytest.raises(Unavailable):
        await hub.probe_unbound(target)
    assert not hub.available(target) and not hub.requires_validation(target)
