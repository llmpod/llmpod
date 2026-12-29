"""Proxy-owned data sessions and independent endpoint readiness."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import httpx
from fastapi import WebSocket, WebSocketDisconnect
from h2.exceptions import H2Error

from llmpod.apps.proxyserver.snapshot import EngineTarget
from llmpod.core.engine_http import raise_for_engine_status
from llmpod.core.node_auth import authenticate_node_headers, read_node_token
from llmpod.db import get_redis
from llmpod.apps.proxyserver.tunnel_state import TunnelState, tunnel_state
from llmpod.services.node_tunnel_service import status_key, status_value
from llmpod.tunnel.h2_session import (
    DRAIN_TIMEOUT_SECONDS,
    BufferBudget,
    Session,
    TunnelBusy,
    TunnelDisconnected,
    Unavailable,
)

log = logging.getLogger(__name__)
_MAX_PENDING_PROBES = 16
_RECHECK_SECONDS = 10
_SUSPECT_INTERVAL = 3.0


class TunnelTransport(httpx.AsyncBaseTransport):
    def __init__(self, hub: DataTunnels, target: EngineTarget, probe: bool):
        self.hub = hub
        self.target = target
        self.probe = probe

    async def handle_async_request(self, request):
        session = self.hub.session(self.target)
        if not session or (not self.probe and not self.hub.available(self.target)):
            raise Unavailable("节点数据隧道不可用")
        return await session.request(request, self.target.instance_id, probe=self.probe)


class _VoiceDeleteTransport(TunnelTransport):
    """删除已解绑端点上的音色。仅本次请求可用独立探测结果，不恢复推理路由。"""

    async def handle_async_request(self, request):
        if request.method != "DELETE" or self.target in self.hub.targets:
            return await super().handle_async_request(request)
        session = await self.hub.probe_unbound(self.target)
        if self.target in self.hub.targets:
            return await super().handle_async_request(request)
        return await session.request(request, self.target.instance_id)


@lru_cache(maxsize=256)
def _engine_url(url: str) -> httpx.URL:
    return httpx.URL(url)


class TunnelChatClient(TunnelTransport):
    """Send one buffered Chat POST through the existing tunnel, without HTTPX retries or redirects."""

    # Only build_request() is used. HTTPX supplies its usual Accept-Encoding
    # and timeout extensions, without a socket pool or shared response cookies.
    _builder = httpx.AsyncClient(transport=httpx.AsyncBaseTransport(), trust_env=False)

    def __init__(self, hub: DataTunnels, target: EngineTarget, timeout: httpx.Timeout | float):
        super().__init__(hub, target, probe=False)
        self.timeout = timeout

    @asynccontextmanager
    async def open_json(
        self, url: str, content: bytes, headers: dict[str, str], *, stream: bool
    ) -> AsyncIterator[httpx.Response]:
        # Reuse only the parsed endpoint. Credentials, query strings and
        # per-request headers must never become cache entries.
        dest = url if "@" in url or "?" in url or "#" in url else _engine_url(url)
        request = self._builder.build_request("POST", dest, content=content, headers=headers, timeout=self.timeout)
        try:
            response = await self.handle_async_request(request)
            try:
                response.request = request
                await raise_for_engine_status(response, stream=stream)
                if not stream:
                    await response.aread()
                yield response
            finally:
                await response.aclose()
        except httpx.RequestError as exc:
            exc.request = request
            raise


ProbeFailure = Literal["capacity", "session", "unsupported", "engine"]


def _probe_failure(error: Exception) -> ProbeFailure:
    if isinstance(error, (TunnelBusy, httpx.PoolTimeout)):
        return "capacity"
    if isinstance(error, (Unavailable, TunnelDisconnected)):
        return "session"
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status == 429 or (status == 503 and "retry-after" in error.response.headers):
            return "capacity"
        if status < 500 or status in (501, 505):
            # An engine can serve inference without exposing an unauthenticated
            # health URL. Never follow redirects or send a customer's API key.
            return "unsupported"
    return "engine"


@dataclass
class Probe:
    session: Session | None
    healthy: bool
    failures: int = 0
    due: float = 0
    last_success: float | None = None
    reason: type[Exception] | None = None
    failure_scope: ProbeFailure | None = None
    recovered_at: float | None = None
    suspect_after: float = 0

    @property
    def needs_validation(self) -> bool:
        return not self.healthy and self.failure_scope == "unsupported"

    def success(self):
        self.last_success = time.monotonic()
        if self.reason is not None:
            self.recovered_at = self.last_success
        self.healthy = True
        self.failures = 0
        self.reason = None
        self.failure_scope = None


class DataTunnels:
    def __init__(self, cfg):
        self.cfg = cfg
        self.buffer_budget = BufferBudget(cfg.tunnel_buffer_budget_mib * 1024**2)
        self.active = set()
        self.active_probes = set()
        self.sessions: dict[str, Session] = {}
        self.probes: dict[EngineTarget, Probe] = {}
        self.pending: dict[EngineTarget, asyncio.Task] = {}
        self.targets: set[EngineTarget] = set()
        self.wake = asyncio.Event()

    def session(self, engine):
        if engine.mode == "tunnel":
            session = self.sessions.get(engine.node_id)
            if session and session.ready.is_set() and not session.draining:
                return session
        return None

    def available(self, engine):
        if not engine:
            return True
        session = self.session(engine)
        if engine.mode == "tunnel" and not session:
            return False
        state = self.probes.get(engine)
        if state is None or state.session is not session:
            return engine.mode == "direct"
        return state.healthy or state.needs_validation

    def requires_validation(self, engine: EngineTarget | None) -> bool:
        """A restricted health path permits a trial request, not unrestricted traffic."""
        return self.validation_token(engine) is not None

    def validation_token(self, engine: EngineTarget | None) -> int | None:
        if engine is None:
            return None
        state = self.probes.get(engine)
        if state and state.needs_validation and state.session is self.session(engine):
            # The inference handler holds this probe until the attempt finishes.
            return id(state)
        return None

    def suspect(self, engine: EngineTarget | None) -> None:
        """Bring the next managed-engine probe forward once, without bypassing backoff."""
        if engine not in self.targets or engine in self.pending:
            return
        state = self.probes.get(engine)
        if not state or state.failure_scope or not state.healthy or state.session is not self.session(engine):
            return
        now = time.monotonic()
        if state.due > now >= state.suspect_after:
            state.due = now
            state.suspect_after = now + _SUSPECT_INTERVAL
            self.wake.set()

    def succeeded(self, engine):
        # Never reopen a suspended target based on a stale in-flight response.
        state = self.probes.get(engine)
        if state and (state.healthy or state.needs_validation) and state.session is self.session(engine):
            state.success()
            state.due = state.last_success + self.cfg.engine_probe_interval

    def client(self, engine, timeout, *, probe=False):
        return httpx.AsyncClient(transport=TunnelTransport(self, engine, probe), timeout=timeout, trust_env=False)

    def voice_delete_client(self, engine, timeout):
        transport = _VoiceDeleteTransport(self, engine, probe=False)
        return httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False)

    def chat_client(self, engine: EngineTarget, timeout: httpx.Timeout | float) -> TunnelChatClient:
        return TunnelChatClient(self, engine, timeout)

    def update(self, entries, *, replace=False):
        targets = set()
        for entry in entries:
            for target in entry.targets:
                if target.engine:
                    targets.add(target.engine)
        if replace:
            for key in self.targets - targets:
                self.probes.pop(key, None)
                if task := self.pending.pop(key, None):
                    task.cancel()
            self.targets = targets
        else:
            self.targets.update(targets)
        self.wake.set()

    def _probe_due(self, target: EngineTarget) -> float:
        state = self.probes.get(target)
        return state.due if state else 0

    async def run(self):
        async with httpx.AsyncClient(trust_env=False, timeout=self.cfg.engine_probe_timeout) as direct:
            try:
                while True:
                    self.wake.clear()
                    # Earliest due first, so persistently slow endpoints cannot
                    # starve the tail of a large snapshot.
                    for target in sorted(self.targets, key=self._probe_due):
                        if len(self.pending) >= _MAX_PENDING_PROBES:
                            break
                        session = self.session(target)
                        if target.mode == "tunnel" and not session:
                            self.probes.pop(target, None)
                            continue
                        state = self.probes.get(target)
                        if state is None or state.session is not session:
                            state = self.probes[target] = Probe(session, target.mode == "direct")
                        if target in self.pending or state.due > time.monotonic():
                            continue
                        self._start_probe(target, state, direct)
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.wake.wait(), 1)
            finally:
                tasks = list(self.pending.values())
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def probe_unbound(self, target: EngineTarget) -> Session:
        """同一实例同时只探测一次，返回通过探测的会话，结果不写入常驻探测表。"""
        session = self.session(target)
        if not session:
            raise Unavailable("节点数据隧道不可用")
        task = self.pending.get(target)
        if task is None:
            if len(self.pending) >= _MAX_PENDING_PROBES:
                raise TunnelBusy("端点探测并发已满")
            task = self._start_probe(target, Probe(session, False), None, unbound=True)
        try:
            state = await asyncio.shield(task)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise Unavailable("端点探测已取消") from None
        if state and state.reason is TunnelBusy:
            raise TunnelBusy("数据隧道并发已满")
        if not state or not state.healthy or state.session is not session or self.session(target) is not session:
            raise Unavailable("原服务实例不可用")
        return session

    def _start_probe(self, target, state, direct, *, unbound=False):
        task = asyncio.create_task(self._probe(target, state, direct, unbound=unbound))
        self.pending[target] = task
        task.add_done_callback(lambda t: self._done(target, t))
        return task

    def _done(self, target, task):
        # 解绑会取消周期探测，此时同一目标可能已有新的独立探测。
        if self.pending.get(target) is task:
            self.pending.pop(target)
        if not task.cancelled() and task.exception():
            log.error("引擎探测任务异常", exc_info=task.exception())
        self.wake.set()

    async def _probe(self, target, state, direct, *, unbound=False):
        if state.session is not self.session(target) or (not unbound and self.probes.get(target) is not state):
            return None
        started = time.monotonic()
        client = direct if state.session is None else self.client(target, self.cfg.engine_probe_timeout, probe=True)
        failure = None
        try:
            url = httpx.URL(target.base).copy_with(path=target.health_path, query=None, fragment=None, userinfo=b"")
            request = httpx.Request("GET", url)
            async with asyncio.timeout(self.cfg.engine_probe_timeout):
                resp = await client.send(request, stream=True, follow_redirects=False, auth=None)
                try:
                    resp.raise_for_status()
                finally:
                    await resp.aclose()
        except Exception as exc:
            failure = exc
        finally:
            if client is not direct:
                await client.aclose()

        # Independent probes for unbound voice deletion are not in self.probes.
        if state.session is not self.session(target) or (not unbound and self.probes.get(target) is not state):
            return None
        interval = self.cfg.engine_probe_interval
        if failure is None:
            if not state.healthy:
                log.info("引擎探测通过 instance=%s", target.instance_id)
            state.success()
        elif state.last_success and state.last_success > started:
            return state
        else:
            state.reason = type(failure)
            state.failure_scope = _probe_failure(failure)
            if state.failure_scope == "engine":
                state.failures += 1
                if state.failures >= self.cfg.engine_probe_failures and state.healthy:
                    state.healthy = False
                    log.warning("暂停向引擎转发请求 instance=%s reason=%s", target.instance_id, state.reason.__name__)
                # Refused connections merit prompt confirmation. A slow engine
                # or a 5xx during load should not be tested in a tight loop.
                if isinstance(failure, httpx.ConnectError):
                    interval = min(interval, 2 ** min(6, state.failures - 1))
        state.due = time.monotonic() + interval * random.uniform(0.9, 1.1)
        return state

    async def serve(self, ws: WebSocket):
        try:
            token = self.cfg.node_token or await asyncio.to_thread(read_node_token, self.cfg)
            admission = authenticate_node_headers(ws.headers, token)
            if not admission or not admission.node_id:
                await ws.close(code=1008)
                return
            node, cluster_id = admission.node_id, admission.cluster_id
            state = await tunnel_state(node, cluster_id)
        except Exception:
            log.exception("数据隧道握手失败")
            state = TunnelState.CLOSED
        if state is not TunnelState.ACTIVE:
            await ws.close(code=1008)
            return
        await ws.accept()
        session = Session(
            ws.receive_bytes,
            ws.send_bytes,
            active=self.active,
            buffer_budget=self.buffer_budget,
            active_probes=self.active_probes,
            limit=self.cfg.tunnel_max_streams,
            node_limit=self.cfg.tunnel_node_max_streams,
            response_window_mib=self.cfg.tunnel_response_window_mib,
        )
        reader = asyncio.create_task(session.run())
        ready = asyncio.create_task(session.ready.wait())
        draining = None
        try:
            await asyncio.wait({ready, reader}, return_when=asyncio.FIRST_COMPLETED)
            if reader.done():
                await reader
                return
            if await tunnel_state(node, cluster_id) is not TunnelState.ACTIVE:
                return
            old = self.sessions.get(node)
            self.sessions[node] = session
            if old:
                old.close()
            self.wake.set()
            while not reader.done():
                # 在线标记仅供管理台展示。
                try:
                    async with asyncio.timeout(3):
                        await get_redis().set(status_key(node), status_value("online"), ex=25)
                except Exception as exc:
                    log.warning("隧道在线状态上报失败 node=%s reason=%s", node, type(exc).__name__)
                done, _ = await asyncio.wait({reader}, timeout=_RECHECK_SECONDS)
                if done:
                    if reader.cancelled():
                        break
                    await reader
                    break
                state = await tunnel_state(node, cluster_id)
                if state is TunnelState.CLOSED:
                    break
                if state is TunnelState.DRAIN and draining is None:
                    # 排空期间注销节点或停用集群时，立即关闭。
                    draining = asyncio.create_task(session.drain(DRAIN_TIMEOUT_SECONDS))
        except (WebSocketDisconnect, httpx.HTTPError, H2Error, TimeoutError):
            log.info("节点数据通道断开 node=%s", node)
        finally:
            ready.cancel()
            session.close()
            if not reader.done() and not reader.cancelling():
                reader.cancel()
            if draining is not None:
                draining.cancel()
                await asyncio.gather(draining, return_exceptions=True)
            await asyncio.gather(ready, reader, return_exceptions=True)
            if self.sessions.get(node) is session:
                self.sessions.pop(node)
                self.wake.set()
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await get_redis().set(status_key(node), status_value("offline"), ex=25)
            with suppress(RuntimeError, WebSocketDisconnect):
                await ws.close()
