"""使用本地 HTTP 服务验证引擎转发与流式连接回收。"""

import asyncio
import gzip
import weakref
from contextlib import asynccontextmanager

import httpx
import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer as _TestServer

from llmpod.core.engine_http import EngineBody, EngineHTTPClient, open_json

pytestmark = pytest.mark.loopback

URL = "http://engine.test/v1/chat/completions"


def _client(capacity, pool=0):
    return EngineHTTPClient(capacity=capacity, timeout=httpx.Timeout(10, pool=pool), trust_env=False)


@asynccontextmanager
async def _server(handler):
    app = web.Application()
    app.router.add_post("/{path:.*}", handler)
    async with _TestServer(app) as server:
        yield f"http://127.0.0.1:{server.port}"


@pytest.mark.parametrize("size", [8190, 8191, 9000])
async def test_long_response_header_accepted_by_both_http_paths(size):
    trace = "x" * size

    async def respond(request):
        return web.Response(body=b"{}", headers={"X-Trace": trace})

    async with _server(respond) as server, _client(1) as client:
        response = await client.post(server, content=b"{}")
        assert response.headers["X-Trace"] == trace
        async with open_json(client, server, b"{}", {}, stream=False) as body:
            assert await body.aread() == b"{}"


async def test_buffered_post_uses_aiohttp_preserving_body_url_and_repeated_headers():
    seen = []

    async def echo(request):
        seen.append((request.raw_path, request.headers.getall("X-Test"), request.transport))
        return web.Response(status=201, body=await request.read(), headers=[("X-Result", "a"), ("X-Result", "b")])

    path = "/v1/chat/completions?name=a%2Fb&n=1&n=2"
    body = '{"model":"测试"}'.encode()
    async with _server(echo) as server, _client(1) as client:
        for _ in range(2):
            response = await client.post(server + path, content=body, headers=[("X-Test", "a"), ("X-Test", "b")])
            assert response.status_code == 201 and response.content == body
            assert response.headers.get_list("X-Result") == ["a", "b"]
        session = client._transport._session
        assert isinstance(session, ClientSession) and not session.closed
        assert seen == [(path, ["a", "b"], seen[0][2])] * 2
    assert session.closed


@pytest.mark.parametrize("before_headers", [True, False])
async def test_buffered_post_read_timeout_before_headers_or_between_events(before_headers):
    calls = []

    async def stall(request):
        calls.append(request.path)
        await request.read()
        if request.path == "/ok":
            return web.Response(body=b"ok")
        if not before_headers:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(b"data: first\n\n")
        await asyncio.Event().wait()  # TestServer cancels the handler on disconnect.

    async with _server(stall) as server, _client(1) as client:
        timeout = httpx.Timeout(2, read=0.15, pool=0)
        lines = []
        with pytest.raises(httpx.ReadTimeout) as error:
            async with client.stream("POST", server + "/stall", content=b"{}", timeout=timeout) as response:
                async for line in response.aiter_lines():
                    lines.append(line)
        assert error.value.request.url == server + "/stall"
        assert lines == ([] if before_headers else ["data: first", ""])
        assert (await client.post(server + "/ok", content=b"{}")).content == b"ok"
        assert calls == ["/stall", "/ok"]  # Never replay a partially sent POST.


@pytest.mark.parametrize("upstream_disconnect", [True, False])
async def test_sse_interrupted_by_engine_or_consumer_releases_connection_and_slot(upstream_disconnect):
    abort, stopped = asyncio.Event(), asyncio.Event()

    async def stream(request):
        await request.read()
        if request.path == "/ok":
            return web.Response(body=b"ok")
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b"data: first\n\n")
        try:
            await abort.wait()
            request.transport.close()  # No terminating chunk.
            return response
        finally:
            stopped.set()

    async with _server(stream) as server, _client(1) as client:
        async with client.stream("POST", server + "/sse", content=b"{}") as response:
            lines = response.aiter_lines()
            assert await anext(lines) == "data: first"
            assert await anext(lines) == ""
            with pytest.raises(httpx.PoolTimeout):
                await client.post(server + "/ok", content=b"{}")
            if upstream_disconnect:
                abort.set()
                with pytest.raises(httpx.RemoteProtocolError):
                    await anext(lines)
        await asyncio.wait_for(stopped.wait(), timeout=2)
        assert (await client.post(server + "/ok", content=b"{}")).content == b"ok"


async def test_gzip_wire_bytes_preserved_and_httpx_decodes_exactly_once():
    body = b"data: first\n\ndata: [DONE]\n\n"
    compressed = gzip.compress(body)

    async def encoded(request):
        await request.read()
        return web.Response(body=compressed, headers={"Content-Encoding": "gzip"})

    async with _server(encoded) as server, _client(1) as client:
        async with client.stream("POST", server, content=b"{}") as response:
            assert response.headers["content-encoding"] == "gzip"
            assert b"".join([part async for part in response.aiter_raw()]) == compressed
        assert (await client.post(server, content=b"{}")).content == body


@pytest.mark.parametrize("no_proxy, expected", [("", b"proxy"), ("127.0.0.1", b"origin")])
async def test_http_proxy_and_no_proxy_apply_to_buffered_posts_across_shards(monkeypatch, no_proxy, expected):
    async def origin(request):
        return web.Response(body=b"origin" + await request.read())

    async def proxy(request):
        return web.Response(body=b"proxy" + await request.read())

    async with _server(origin) as server, _server(proxy) as proxy_url:
        for key in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            monkeypatch.delenv(key, raising=False)
            monkeypatch.delenv(key.upper(), raising=False)
        monkeypatch.delenv("REQUEST_METHOD", raising=False)
        monkeypatch.setenv("HTTP_PROXY", proxy_url)
        monkeypatch.setenv("NO_PROXY", no_proxy)
        async with EngineHTTPClient(capacity=33, timeout=httpx.Timeout(2)) as client:
            # Keep the first slot occupied so a child pool handles the second request.
            async with client.stream("POST", server + "/chat", content=b"1") as first:
                assert (await client.post(server + "/chat", content=b"2")).content == expected + b"2"
                assert await first.aread() == expected + b"1"


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "6"}])
async def test_streaming_upload_falls_back_to_httpx_even_with_known_length(headers):
    async def chunks():
        yield b"abc"
        await asyncio.sleep(0)
        yield b"def"

    async def echo(request):
        return web.Response(body=await request.read())

    async with _server(echo) as server, _client(1) as client:
        response = await client.post(server, content=chunks(), headers=headers)
        assert response.content == b"abcdef"
        assert client._transport._session is None


def _json(client, url, *, stream=False):
    return open_json(
        client,
        url,
        b'{"test":true}',
        {"content-type": "application/json", "Authorization": "Bearer demo"},
        stream=stream,
    )


async def test_native_json_preserves_query_and_headers_without_building_httpx_objects(monkeypatch):
    seen = []

    async def echo(request):
        seen.append(
            (request.raw_path, request.headers.getall("Authorization"), request.content_type, await request.json())
        )
        return web.Response(body=b'{"ok":true}')

    def unexpected(*args, **kwargs):
        pytest.fail("plain JSON should not need an HTTPX request")

    async with _server(echo) as server, _client(1) as client:
        monkeypatch.setattr(client, "build_request", unexpected)
        async with _json(client, server + "/v1/chat?name=a%2Fb&n=1&n=2") as response:
            assert isinstance(response, EngineBody)
            assert await response.aread() == b'{"ok":true}'
    assert seen == [("/v1/chat?name=a%2Fb&n=1&n=2", ["Bearer demo"], "application/json", {"test": True})]


async def test_native_sse_holds_shared_slot_and_decodes_split_utf8_without_waiting_for_eof():
    resume = asyncio.Event()

    async def stream(request):
        if request.path == "/ok":
            return web.Response(body=b"ok")
        r = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await r.prepare(request)
        data = "data: 字\n\n".encode()
        await r.write(data[:7])
        await resume.wait()
        await r.write(data[7:])
        return r

    async with _server(stream) as server, _client(1) as client:
        async with _json(client, server, stream=True) as response:
            chunks = response.aiter_text()
            assert await asyncio.wait_for(anext(chunks), 1) == "data: "
            with pytest.raises(httpx.PoolTimeout):
                await client.post(server + "/ok", content=b"{}")
            resume.set()
            assert "".join([chunk async for chunk in chunks]) == "字\n\n"
        async with client.stream("POST", server + "/ok", content=b"{}"):
            with pytest.raises(httpx.PoolTimeout):
                async with _json(client, server + "/ok"):
                    pytest.fail("the regular HTTPX stream holds the only slot")
        async with _json(client, server + "/ok") as response:
            assert await response.aread() == b"ok"


@pytest.mark.parametrize("status", [200, 307, 429])
async def test_native_compressed_body_and_error_details_do_not_require_another_send(status):
    urls = []
    body = b'{"error":{"message":"rate limited"}}'

    async def handler(request):
        urls.append(request.path)
        return web.Response(
            status=status, body=gzip.compress(body), headers={"Content-Encoding": "gzip", "Location": "/new"}
        )

    async with _server(handler) as server, _client(1) as client:
        if status == 200:
            async with _json(client, server, stream=True) as r:
                assert await r.aread() == body
        else:
            with pytest.raises(httpx.HTTPStatusError) as caught:
                async with _json(client, server, stream=status != 307):
                    pytest.fail("status must be checked before yielding the stream")
            assert caught.value.response.status_code == status
            assert caught.value.response.content == body
        assert urls == ["/"]


@pytest.mark.parametrize("stream", [False, True])
async def test_native_large_compressed_error_preserves_status_and_retry_after(stream):
    raw = b"a" * (1024 * 1024)

    async def handler(request):
        if request.path == "/ok":
            return web.Response(body=b"ok")
        return web.Response(
            status=429, body=gzip.compress(raw), headers={"Content-Encoding": "gzip", "Retry-After": "5"}
        )

    async with _server(handler) as server, _client(1) as client:
        with pytest.raises(httpx.HTTPStatusError) as raised:
            async with _json(client, server, stream=stream):
                pytest.fail("error response should be rejected before yielding")
        response = raised.value.response
        assert response.status_code == 429 and response.headers["retry-after"] == "5"
        assert response.content == raw[:16384]
        async with _json(client, server + "/ok") as response:
            assert await response.aread() == b"ok"


@pytest.mark.parametrize("stream", [False, True])
async def test_native_read_timeout_with_broken_body_releases_slot(stream):
    async def handler(request):
        if request.path == "/ok":
            return web.Response(body=b"ok")
        r = web.StreamResponse()
        await r.prepare(request)
        await asyncio.Event().wait()

    async with _server(handler) as server, _client(1) as client:
        client.timeout = httpx.Timeout(2, read=0.1, pool=0)
        with pytest.raises(httpx.ReadTimeout) as caught:
            async with _json(client, server + "/stall", stream=stream) as response:
                if stream:
                    await anext(response.aiter_text())
                else:
                    await response.aread()
        assert caught.value.request.url == server + "/stall"
        async with _json(client, server + "/ok") as response:
            assert await response.aread() == b"ok"


async def test_cancel_during_native_post_releases_slot_without_replaying():
    started = asyncio.Event()
    seen = []

    async def handler(request):
        seen.append(request.path)
        if request.path == "/wait":
            started.set()
            await asyncio.Event().wait()
        return web.Response(body=b"ok")

    async with _server(handler) as server, _client(1) as client:

        async def send():
            async with _json(client, server + "/wait"):
                pytest.fail("cancelled request received a response")

        task = asyncio.create_task(send())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with _json(client, server + "/ok") as response:
            assert await response.aread() == b"ok"
        assert seen == ["/wait", "/ok"]


async def test_json_honors_environment_proxy(monkeypatch):
    async def handler(request):
        return web.Response(body=b"proxy")

    async with _server(handler) as proxy:
        for name in ("no_proxy", "NO_PROXY", "http_proxy", "REQUEST_METHOD"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("HTTP_PROXY", proxy)
        async with EngineHTTPClient(capacity=1, timeout=httpx.Timeout(2)) as client:
            async with _json(client, URL) as response:
                assert isinstance(response, httpx.Response)
                assert await response.aread() == b"proxy"


async def test_native_sse_falls_back_to_httpx_for_custom_charset():
    async def handler(request):
        return web.Response(body=b"caf\xe9", headers={"Content-Type": "text/event-stream; charset=iso-8859-1"})

    async with _server(handler) as server, _client(1) as client:
        async with _json(client, server, stream=True) as response:
            assert "".join([piece async for piece in response.aiter_text()]) == "café"


@pytest.mark.parametrize("stream", [False, True])
async def test_engine_client_does_not_retain_a_closed_response_until_gc(stream):
    async def echo(request):
        return web.Response(body=await request.read())

    async with _server(echo) as server, _client(1) as client:
        data = b"a" * 524288
        response = await client.send(httpx.Request("POST", server, content=data), stream=stream)
        assert await response.aread() == data
        assert response.elapsed.total_seconds() >= 0
        assert response.content == data
        ref = weakref.ref(response)
        del response
        assert ref() is None


async def test_sse_redirect_rejected_at_headers_without_reading_or_following():
    seen = []

    async def redirect(request):
        seen.append(request.path)
        await request.read()
        r = web.StreamResponse(status=307, headers={"Location": "/new"})
        await r.prepare(request)
        await asyncio.Event().wait()

    async with _server(redirect) as server, _client(1) as client:
        async with asyncio.timeout(2):
            with pytest.raises(httpx.HTTPStatusError) as caught:
                async with _json(client, server, stream=True):
                    pytest.fail("redirect was accepted")
        assert caught.value.response.status_code == 307
        assert seen == ["/"]
