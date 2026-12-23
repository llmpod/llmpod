"""Local engine HTTP access shared by the control and data adapters."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import websockets

from llmpod.core.async_cleanup import finish_cleanup
from llmpod.core.engine_http import EngineBody, EngineHTTPClient
from llmpod.core.node_auth import node_headers
from llmpod.tunnel.contract import EngineService
from llmpod.tunnel.h2_session import DRAIN_TIMEOUT_SECONDS, MAX_MESSAGE, MAX_STREAMS, REQUEST_HEADERS, Session, Stream
from llmpod.tunnel.schemas.engine import EngineRequest, EngineResponse, engine_health_path
from llmpod.tunnel.schemas.system import DATA_TUNNEL_VERSION
from llmpod.utils.docker_naming import (
    LABEL_ENGINE_PORT,
    LABEL_ENGINE_TYPE,
    LABEL_INSTANCE_ID,
    LABEL_MANAGED,
    LABEL_NODE_ID,
)

log = logging.getLogger(__name__)
_POST = {
    "/v1/" + p
    for p in (
        "chat/completions",
        "responses",
        "messages",
        "messages/count_tokens",
        "embeddings",
        "rerank",
        "images/generations",
        "images/edits",
        "audio/transcriptions",
        "audio/translations",
        "audio/speech",
        "audio/voices",
    )
}
_RESPONSE_HEADERS = {
    b"content-type",
    b"content-encoding",
    b"content-length",
    b"content-disposition",
    b"retry-after",
    b"x-request-id",
    b"x-audio-truncated",
    b"x-vllm-omni-input-tokens",
    b"x-vllm-omni-output-tokens",
    b"x-vllm-omni-total-tokens",
}
_MAX_CONTROL_BYTES = 1024 * 1024
_CONTROL_SLOTS = 4


def _buffered_headers_supported(headers) -> bool:
    for key, value in headers:
        if key not in REQUEST_HEADERS or not isinstance(value, bytes) or not value.isascii():
            return False
    return True


@dataclass(frozen=True)
class LocalEngine:
    port: int
    kind: str

    def url(self, path: str) -> str:
        port = self.port + (2 if self.kind == "mindie" and path == "/metrics" else 0)
        return f"http://127.0.0.1:{port}{path}"

    @property
    def health_path(self):
        return engine_health_path(self.kind)


class EngineProxyService:
    """Use only running managed container labels. No client-selected addresses."""

    def __init__(self, deployer, node_id, store=None):
        self.deployer = deployer
        self.node_id = node_id
        self.store = store
        self.targets: dict[str, LocalEngine] = {}
        self._legacy_names: dict[str, str] = {}
        self.expire = 0.0
        self.lock = asyncio.Lock()
        self._client: EngineHTTPClient | None = None

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _refresh_targets(self) -> None:
        containers = await self.deployer.list(label_filter=[f"{LABEL_MANAGED}=true"], all=False)
        node_id = self.node_id()
        targets = {}
        legacy = {}
        for item in containers:
            labels = item.labels
            key = labels.get(LABEL_INSTANCE_ID)
            if not key or item.state != "running" or labels.get(LABEL_MANAGED) != "true":
                continue
            if not node_id or labels.get(LABEL_NODE_ID) != node_id:
                continue
            port = labels.get(LABEL_ENGINE_PORT)
            if not port and self.store and LABEL_ENGINE_TYPE not in labels:
                # Headless workers also lack these labels. Only query the launch
                # record if the caller actually requests this instance.
                legacy[key] = item.name
            elif port and str(port).isdecimal() and 0 < int(port) <= 65535:
                targets[key] = LocalEngine(int(port), labels.get(LABEL_ENGINE_TYPE, ""))
        self.targets = targets
        self._legacy_names = legacy
        self.expire = time.monotonic() + 1

    async def resolve(self, instance_id: str) -> LocalEngine:
        async with self.lock:
            if time.monotonic() >= self.expire:
                await self._refresh_targets()
            if instance_id not in self.targets and instance_id in self._legacy_names:
                name = self._legacy_names[instance_id]
                port = await self.store.legacy_engine_port(instance_id, name)
                if port and 0 < port <= 65535:
                    self.targets[instance_id] = LocalEngine(port, "")
            if instance_id not in self.targets:
                raise LookupError("本机没有对应的运行中引擎")
            return self.targets[instance_id]

    @asynccontextmanager
    async def request(self, engine, method, path, *, headers=(), content=None):
        if self._client is None:
            self._client = EngineHTTPClient(
                capacity=MAX_STREAMS + _CONTROL_SLOTS,
                trust_env=False,
                timeout=httpx.Timeout(1200, connect=3, pool=3),
            )
        url = engine.url(path)

        def request():
            # Never inherit cookies, credentials or redirects across engines.
            return httpx.Request(method, url, headers=headers, content=content)

        # The data channel supplies allowlisted byte headers. For an already
        # complete upload keep the response raw, including compression and SSE.
        if (
            method == "POST"
            and isinstance(content, bytes)
            and 0 < len(content) <= 1024 * 1024
            and isinstance(headers, list)
            and _buffered_headers_supported(headers)
            and (dest := self._client.direct_url(url)) is not None
        ):
            outgoing = []
            for key, value in headers:
                outgoing.append((key.decode("ascii"), value.decode("ascii")))
            async with self._client.buffered_post(dest, outgoing, content, request) as body:
                yield body
            return
        response = await self._client.send(request(), stream=True, follow_redirects=False)
        try:
            yield response
        finally:
            await response.aclose()

    async def forward(self, stream: Stream):
        headers = dict(stream.headers)
        instance_id = headers[b"x-instance-id"].decode("ascii")
        method = headers[b":method"].decode("ascii")
        path = headers[b":path"].decode("ascii")
        valid = (
            (method == "POST" and path in _POST)
            or (method == "GET" and path in {"/health", "/v1/models", "/v1/audio/voices"})
            or (method == "DELETE" and re.fullmatch(r"/v1/audio/voices/[\w-]{1,128}", path))
        )
        if not valid:
            raise ValueError("数据通道禁止该操作")
        engine = await self.resolve(instance_id)
        forwarded = [(k, v) for k, v in stream.headers if k in REQUEST_HEADERS]
        content = None
        if method == "POST":
            stream.check()
            # Headers and small bodies normally arrive in the same WS read.
            # Do not buffer an unfinished upload or wait for its last chunk.
            content = bytes(stream.pending) if stream.eof else stream
        async with self.request(engine, method, path, headers=forwarded, content=content) as response:
            if isinstance(response, EngineBody):
                status = response.response.status
                raw = response.response.raw_headers
                fields = response.response.headers
            else:
                status = response.status_code
                raw = response.headers.raw
                fields = response.headers
            outgoing = [(b":status", str(status).encode())]
            for key, value in raw:
                name = key.lower()
                if name in _RESPONSE_HEADERS:
                    outgoing.append((name, value))
            # An uncompressed, length-delimited JSON response can usually fit
            # in a single frame. Do not wait for an SSE or chunked body here.
            length = fields.get("content-length", "")
            if (
                length.isdecimal()
                and len(length) <= 5
                and int(length) <= 16 * 1024
                and fields.get("content-type", "").partition(";")[0] == "application/json"
                and "content-encoding" not in fields
                and "transfer-encoding" not in fields
            ):
                body = await response.aread()
                await stream.send_buffered_response(outgoing, body)
                return
            if isinstance(response, EngineBody):
                await stream.start_response(outgoing, response.response.content.read_nowait)
                await stream.send(response)
            else:
                await stream.start_response(outgoing)
                await stream.send(response.aiter_raw())


class ControlAdapter(EngineService):
    def __init__(self, proxy: EngineProxyService):
        self.proxy = proxy
        self.slots = asyncio.Semaphore(_CONTROL_SLOTS)

    async def request(self, request: EngineRequest) -> EngineResponse:
        async with asyncio.timeout(5), self.slots:
            engine = await self.proxy.resolve(request.instance_id)
            method, path = {
                "health": ("GET", engine.health_path),
                "models": ("GET", "/v1/models"),
                "metrics": ("GET", "/metrics"),
                "sleep": ("POST", "/sleep"),
                "wake_up": ("POST", "/wake_up"),
            }[request.operation]
            async with self.proxy.request(engine, method, path, headers={"accept-encoding": "identity"}) as resp:
                data = bytearray()
                async for block in resp.aiter_bytes():
                    if len(data) + len(block) > _MAX_CONTROL_BYTES:
                        raise ValueError("引擎管理响应超过 1 MiB 限制")
                    data.extend(block)
                return EngineResponse(status=resp.status_code, body=data.decode("utf-8", errors="replace"))


class DataLink:
    """Keep the data connection independent of control WebSocket reconnects."""

    def __init__(self, proxy: EngineProxyService, *, token: str, cluster_id: int):
        self.proxy = proxy
        self.token = token
        self.cluster_id = cluster_id
        self.task: asyncio.Task | None = None
        self.params = None
        self.paused = False
        self.session: Session | None = None
        self.lock = asyncio.Lock()

    async def configure(self, params):
        async with self.lock:
            # A control reconnect repeats the configuration even while SSE streams are active.
            if params == self.params and self.task and not self.task.done():
                return
            await finish_cleanup(self._stop_locked())
            self.params = params if params.get("version") == DATA_TUNNEL_VERSION else None
            if self.params and not self.paused:
                self.task = asyncio.create_task(self._run(params))

    async def suspend(self):
        async with self.lock:
            self.paused = True
            try:
                if self.session:
                    await self.session.drain(DRAIN_TIMEOUT_SECONDS)
            finally:
                # The upgrade runs on the control channel, which may disconnect
                # mid-drain. Reap the old loop before rollback can resume it.
                await finish_cleanup(self._stop_locked())

    async def resume(self):
        async with self.lock:
            if self.paused and self.params:
                self.task = asyncio.create_task(self._run(self.params))
            self.paused = False

    async def stop(self):
        async with self.lock:
            await finish_cleanup(self._stop_locked())

    async def _stop_locked(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def _run(self, params):
        headers = node_headers(self.token, self.cluster_id, params["node_id"])
        delay = 1
        while True:
            try:
                async with websockets.connect(
                    params["url"],
                    additional_headers=headers,
                    compression=None,
                    max_size=MAX_MESSAGE,
                    max_queue=4,
                    close_timeout=2,
                ) as ws:
                    self.session = Session(ws.recv, ws.send, self.proxy.forward)
                    delay = 1
                    reader = asyncio.create_task(self.session.run())
                    try:
                        await reader
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling() or self.paused:
                            raise
            except Exception as exc:
                log.warning("数据隧道不可用 (%s)，%ds 后重连", type(exc).__name__, delay)
            finally:
                self.session = None
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)
