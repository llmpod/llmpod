"""Bounded HTTPX pools for long-lived inference requests."""

from __future__ import annotations

import asyncio
import codecs
import zlib
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

import aiohttp
import anyio
import httpx
from yarl import URL

from llmpod.utils.async_cleanup import finish_cleanup

_ERROR_BODY_LIMIT = 16 * 1024


def _decode_error_body(data: bytes, encoding: str) -> bytes:
    """Limit decompression as well as bytes read from an unsuccessful reply."""
    if encoding in ("", "identity"):
        return data
    if encoding in ("gzip", "deflate"):
        with suppress(zlib.error):
            return zlib.decompressobj(32 + zlib.MAX_WBITS).decompress(data, _ERROR_BODY_LIMIT)
    if encoding == "deflate":
        # Some engines send raw DEFLATE without the zlib wrapper.
        with suppress(zlib.error):
            return zlib.decompressobj(-zlib.MAX_WBITS).decompress(data, _ERROR_BODY_LIMIT)
    return b""


async def _bounded_error_response(response: httpx.Response) -> httpx.Response:
    """Keep the status and retry hints even if the optional diagnostic body stalls or breaks."""
    if response.is_stream_consumed:
        if len(response.content) <= _ERROR_BODY_LIMIT:
            return response
        content = response.content[:_ERROR_BODY_LIMIT]
    else:
        raw = bytearray()
        try:
            async with asyncio.timeout(2):
                async for block in response.aiter_raw():
                    raw.extend(block[: _ERROR_BODY_LIMIT - len(raw)])
                    if len(raw) >= _ERROR_BODY_LIMIT:
                        break
        except (httpx.RequestError, TimeoutError):
            pass
        finally:
            with suppress(httpx.RequestError):
                await response.aclose()
        content = _decode_error_body(bytes(raw), response.headers.get("content-encoding", "").lower().strip())
    headers = response.headers.copy()
    for name in ("content-length", "content-encoding", "transfer-encoding"):
        headers.pop(name, None)
    return httpx.Response(response.status_code, headers=headers, content=content, request=response.request)


async def raise_for_engine_status(response: httpx.Response, *, stream: bool = True) -> None:
    """Check status before buffering a body. Streaming redirects may never finish."""
    if response.is_success:
        return
    if not stream or response.is_error:
        response = await _bounded_error_response(response)
    else:
        await response.aclose()
    response.raise_for_status()


async def post_engine(client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
    """Buffer successful replies only, including when using the tunnel's plain HTTPX client."""
    if isinstance(client, EngineHTTPClient):
        response = await client.post(url, **kwargs)
        response.raise_for_status()
        return response
    async with client.stream("POST", url, **kwargs) as response:
        await raise_for_engine_status(response, stream=False)
        await response.aread()
        return response


async def _httpx_io[T](work: Awaitable[T], *, eager: bool = False) -> T:
    """Cancel pending I/O without interrupting httpcore's own close scopes."""
    scope = anyio.CancelScope()

    async def run() -> T:
        with scope:
            return await work
        raise asyncio.CancelledError

    # Only reads may finish synchronously. A cancelled send still needs
    # a checkpoint to reclaim a response that arrived during cancellation.
    if eager:
        task = asyncio.Task(run(), loop=asyncio.get_running_loop(), eager_start=True)
        if task.done():
            return task.result()
    else:
        task = asyncio.create_task(run())
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # A protocol error or timeout may have started cleanup even before
        # this first cancellation. Task.cancel() would bypass httpcore's
        # AnyIO shield, stranding the connection in the ACTIVE state.
        scope.cancel()

        async def drain() -> None:
            try:
                result = await task
            except (asyncio.CancelledError, Exception):
                return
            if isinstance(result, httpx.Response):
                await result.aclose()

        await finish_cleanup(drain())
        raise


class _HTTPXStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream):
        self.stream = stream

    async def __aiter__(self):
        loop = asyncio.get_running_loop()
        chunks = aiter(self.stream)
        count = 0
        while True:
            try:
                chunk = await _httpx_io(anext(chunks), eager=loop.get_task_factory() is None)
            except StopAsyncIteration:
                return
            # Give other streams a turn even when a whole burst is already
            # buffered. A synchronous trace callback can also cancel the reader.
            count += 1
            owner = asyncio.current_task()
            if count >= 16 or (owner and owner.cancelling()):
                await asyncio.sleep(0)
                count = 0
            yield chunk

    async def aclose(self):
        # HTTPX and httpcore both set their closed flag before actually
        # returning the connection. A cancelled close cannot be retried.
        await finish_cleanup(self.stream.aclose())


class _HTTPXTransport(httpx.AsyncHTTPTransport):
    """Protect the pool before HTTPX can auto-close a response at EOF."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await _httpx_io(super().handle_async_request(request))
        assert isinstance(response.stream, httpx.AsyncByteStream)
        response.stream = _HTTPXStream(response.stream)
        return response


class _LeasedStream(httpx.AsyncByteStream):
    """Hold the slot while the caller is reading a streaming response."""

    def __init__(self, stream: httpx.AsyncByteStream, release: Callable[[], None]):
        self.stream = stream
        self.release = release

    def __aiter__(self):
        return self.stream.__aiter__()

    async def aclose(self):
        try:
            await self.stream.aclose()
        finally:
            # HTTPX binds the stream back to its response to record elapsed
            # time. Drop the closed stream so both bodies can be freed now.
            self.stream = httpx.ByteStream(b"")
            self.release()


async def aiter_utf8(source: AsyncIterable[bytes]) -> AsyncIterator[str]:
    """Decode uncompressed UTF-8 incrementally, including split SSE tokens."""
    decode = codecs.getincrementaldecoder("utf-8")(errors="replace").decode
    async for chunk in source:
        if text := decode(chunk):
            yield text
    if tail := decode(b"", final=True):
        yield tail


class EngineBody(httpx.AsyncByteStream):
    """Raw engine data. Only use aiter_text for uncompressed UTF-8."""

    def __init__(self, response: aiohttp.ClientResponse, request: Callable[[], httpx.Request]):
        self.response = response
        self.request = request

    async def __aiter__(self):
        try:
            async for block in self.response.content.iter_any():
                yield block
        except TimeoutError as exc:
            raise httpx.ReadTimeout("engine response timed out", request=self.request()) from exc
        except aiohttp.ClientError as exc:
            raise httpx.RemoteProtocolError("incomplete engine response", request=self.request()) from exc

    async def aread(self) -> bytes:
        try:
            return await self.response.content.read()
        except TimeoutError as exc:
            raise httpx.ReadTimeout("engine response timed out", request=self.request()) from exc
        except aiohttp.ClientError as exc:
            raise httpx.RemoteProtocolError("incomplete engine response", request=self.request()) from exc

    def aiter_text(self) -> AsyncIterator[str]:
        return aiter_utf8(self)

    async def aclose(self):
        # aiohttp returns fully read connections to the pool automatically.
        # Release also closes a connection discarded partway through SSE.
        self.response.release()


class _RequestBody(aiohttp.BytesPayload):
    def __init__(self, data: bytes, timeout: float | None):
        super().__init__(data)
        self.timeout = timeout

    async def write_with_length(self, writer, content_length):
        async with asyncio.timeout(self.timeout):
            await super().write_with_length(writer, content_length)


class _EngineTransport(_HTTPXTransport):
    """Use aiohttp's native HTTP/1 parser for buffered engine POSTs.

    HTTPX still handles TLS, environment proxy mounts, streaming uploads and
    management requests. Never retry through the other transport after a send.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._capacity = kwargs["limits"].max_connections
        self._session: aiohttp.ClientSession | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if request.method != "POST" or url.scheme != "http" or url.userinfo:
            return await super().handle_async_request(request)
        try:
            body = request.content
        except httpx.RequestNotRead:
            return await super().handle_async_request(request)

        t = request.extensions["timeout"]
        if (
            not body
            or len(body) > 1024 * 1024
            or "transfer-encoding" in request.headers
            or "expect" in request.headers
            or request.headers.encoding != "ascii"
            or t.get("read") == 0
            or t.get("connect") == 0
            or t.get("write") == 0
        ):
            return await super().handle_async_request(request)
        response = await self.post_buffered(
            URL(str(url), encoded=True), request.headers.multi_items(), body, t, lambda: request
        )
        try:
            return httpx.Response(
                response.status, headers=response.raw_headers, stream=EngineBody(response, lambda: request)
            )
        except BaseException:
            response.release()
            raise

    async def post_buffered(self, url: URL, headers, body: bytes, t: dict, request: Callable[[], httpx.Request]):
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=self._capacity, keepalive_timeout=5),
                # Match httpcore's 100 KiB HTTP/1.1 parsing budget for long trace headers.
                max_field_size=100 * 1024,
                auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                skip_auto_headers={"Accept", "Accept-Encoding", "Content-Type", "User-Agent"},
            )
        timeout = aiohttp.ClientTimeout(
            total=None, connect=t.get("connect"), sock_read=t.get("read"), ceil_threshold=float("inf")
        )
        try:
            return await self._session.post(
                url,
                headers=headers,
                data=_RequestBody(body, t.get("write")),
                allow_redirects=False,
                timeout=timeout,
            )
        except aiohttp.ConnectionTimeoutError as exc:
            raise httpx.ConnectTimeout("engine connection timed out", request=request()) from exc
        except aiohttp.SocketTimeoutError as exc:
            raise httpx.ReadTimeout("engine response timed out", request=request()) from exc
        except TimeoutError as exc:
            raise httpx.WriteTimeout("engine upload timed out", request=request()) from exc
        except aiohttp.ClientConnectorError as exc:
            raise httpx.ConnectError("engine connection failed", request=request()) from exc
        except aiohttp.ClientError as exc:
            raise httpx.RemoteProtocolError("engine request failed", request=request()) from exc

    async def aclose(self):
        if self._session is not None:
            await self._session.close()
        await super().aclose()


class _EnginePool(httpx.AsyncClient):
    _transport: _EngineTransport

    # Passing transport= to AsyncClient suppresses HTTP_PROXY/NO_PROXY.
    # Keep HTTPX's mount selection and protect both kinds of connection pool.
    def _init_transport(self, **kwargs):
        kwargs.pop("transport")
        return _EngineTransport(**kwargs)

    def _init_proxy_transport(self, proxy, **kwargs):
        return _HTTPXTransport(proxy=proxy, **kwargs)


class EngineHTTPClient(_EnginePool):
    """Distribute requests across small pools under one admission limit.

    httpcore scans the pool on each request and release, including idle
    connections. Split the configured budget exactly, keeping the normal
    HTTPX environment proxy, TLS, request building and timeout handling.
    """

    def __init__(self, *, capacity: int, timeout: httpx.Timeout, trust_env: bool = True):
        if capacity < 1:
            raise ValueError("engine connection capacity must be positive")
        self._urls: dict[str, URL] = {}
        self._slots = asyncio.Semaphore(capacity)
        count = min(128, max(1, (capacity + 31) // 32))
        size, extra = divmod(capacity, count)
        self.capacities = [size + (i < extra) for i in range(count)]
        self._busy = [0] * count
        self._ssl = httpx.create_ssl_context(trust_env=trust_env)
        self._children: dict[int, _EnginePool] = {}
        super().__init__(verify=self._ssl, trust_env=trust_env, timeout=timeout, limits=self._limits(0))

    def _limits(self, slot: int) -> httpx.Limits:
        size = self.capacities[slot]
        return httpx.Limits(max_connections=size, max_keepalive_connections=size)

    async def _lease(self, timeout, request: Callable[[], httpx.Request]) -> tuple[_EnginePool, Callable[[], None]]:
        if self._slots.locked():
            try:
                async with asyncio.timeout(timeout):
                    await self._slots.acquire()
            except TimeoutError as exc:
                raise httpx.PoolTimeout("engine connection pool full", request=request()) from exc
        else:
            await self._slots.acquire()
        # Larger pools come first. Holding one admission slot means the least
        # occupied pool always has a free connection (capacities differ by at
        # most one after the even split), so the scan never needs a fallback.
        slot = min(range(len(self._busy)), key=self._busy.__getitem__)
        self._busy[slot] += 1
        released = False

        def release():
            nonlocal released
            if not released:
                released = True
                self._busy[slot] -= 1
                self._slots.release()

        try:
            if self.is_closed:
                raise RuntimeError("engine client closed")
            if slot == 0:
                return self, release
            if slot not in self._children:
                self._children[slot] = _EnginePool(
                    verify=self._ssl, trust_env=self.trust_env, timeout=self.timeout, limits=self._limits(slot)
                )
            return self._children[slot], release
        except BaseException:
            release()
            raise

    async def send(self, request: httpx.Request, *, stream: bool = False, **kwargs) -> httpx.Response:
        timeout = request.extensions.get("timeout", {}).get("pool", self.timeout.pool)
        pool, release = await self._lease(timeout, lambda: request)
        try:
            # HTTPX's default buffered send eagerly reads the body regardless of status.
            response = await _EnginePool.send(pool, request, stream=True, **kwargs)
            if not stream:
                try:
                    if response.is_success:
                        await response.aread()
                    else:
                        response = await _bounded_error_response(response)
                except BaseException:
                    await response.aclose()
                    raise
            if response.is_closed:
                # Buffered content is held separately by the response.
                response.stream = httpx.ByteStream(b"")
                release()
            else:
                assert isinstance(response.stream, httpx.AsyncByteStream)
                response.stream = _LeasedStream(response.stream, release)
            return response
        except BaseException:
            release()
            raise

    def direct_url(self, url: str) -> URL | None:
        """Resolve proxy mounts before taking the direct path. Only cache engine URLs."""
        if url in self._urls:
            return self._urls[url]
        parsed = httpx.URL(url)
        if (
            parsed.scheme != "http"
            or not parsed.host
            or parsed.userinfo
            or self._transport_for_url(parsed) is not self._transport
        ):
            return None
        if len(self._urls) >= 256:
            self._urls.clear()
        self._urls[url] = dest = URL(str(parsed), encoded=True)
        return dest

    @asynccontextmanager
    async def buffered_post(
        self, dest: URL, headers: list[tuple[str, str]], content: bytes, request: Callable[[], httpx.Request]
    ) -> AsyncIterator[EngineBody]:
        """Send a complete body to a direct HTTP engine, keeping the slot until close."""
        pool, release = await self._lease(self.timeout.pool, request)
        try:
            response = await pool._transport.post_buffered(dest, headers, content, self.timeout.as_dict(), request)
            try:
                yield EngineBody(response, request)
            finally:
                response.release()
        finally:
            release()

    async def aclose(self):
        await asyncio.gather(super().aclose(), *(child.aclose() for child in self._children.values()))

    async def __aexit__(self, exc_type, exc_value, traceback):
        # AsyncClient.__aexit__ closes only its own transports.
        await self.aclose()


@asynccontextmanager
async def open_json(
    client: httpx.AsyncClient, url: str, content: bytes, headers: dict[str, str], *, stream: bool
) -> AsyncIterator[EngineBody | httpx.Response]:
    """POST adapter-generated JSON, preserving HTTPX errors and content decoding.

    Avoid building HTTPX request/response objects for plain successful engine
    replies. A stream holds the same slot as a regular client.send() until close.
    """
    if (
        isinstance(client, EngineHTTPClient)
        and isinstance(client._transport, _EngineTransport)
        and client.auth is None
        and not client.follow_redirects
        and not client.params
        and not any(client.event_hooks.values())
        and 0 < len(content) <= 1024 * 1024
        and all(
            k.lower() in ("authorization", "content-type") and v.isascii() and k not in client.headers
            for k, v in headers.items()
        )
        and 0 not in (client.timeout.read, client.timeout.connect, client.timeout.write)
        and not any(k in client.headers for k in ("content-length", "transfer-encoding", "expect"))
        and (dest := client.direct_url(url)) is not None
    ):

        def request():
            return client.build_request("POST", url, content=content, headers=headers)

        outgoing = [*client.headers.multi_items(), *headers.items()]
        async with client.buffered_post(dest, outgoing, content, request) as body:
            native = body.response
            if (
                200 <= native.status < 300
                and "Content-Encoding" not in native.headers
                and (not stream or "charset" not in native.headers.get("Content-Type", "").lower())
            ):
                yield body
            else:
                # Decode compressed/non-UTF-8 responses on the original stream.
                wrapped = httpx.Response(native.status, headers=native.raw_headers, request=request(), stream=body)
                await raise_for_engine_status(wrapped, stream=stream)
                yield wrapped
    elif stream:
        async with client.stream("POST", url, content=content, headers=headers) as response:
            await raise_for_engine_status(response)
            yield response
    else:
        yield await post_engine(client, url, content=content, headers=headers)
