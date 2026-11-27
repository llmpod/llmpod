"""受控的 HTTP 上游：按脚本回放响应，用于验证驱动的计时与错误路径。

不是真实模型，也不经过真实网关——只验证「执行器作为客户端」这一侧：它能否把各种
响应形状正确地计时、归类、采集。响应脚本化到每个 chunk 的发送时刻，所以首 Token
延迟、块间隔都是已知常量，测出来的数可以精确对拍。

用法::

    server = await ScriptedServer.start()
    server.on("/v1/chat/completions", respond.sse(ttfb=0.05, chunks=[...], interval=0.01))
    async with httpx.AsyncClient(base_url=server.base_url) as client:
        ...
    await server.stop()
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Awaitable, Callable

# 每个脚本化响应允许的最大误差（秒）：本机回环 + 事件循环调度，正常远小于此
TOLERANCE = 0.08


class ScriptedServer:
    """进程内的脚本化 HTTP 服务器。同一时刻只服务本进程的测试，不监听对外地址。"""

    def __init__(self) -> None:
        self._server: asyncio.Server | None = None
        self._routes: dict[str, Callable[[dict, dict], Awaitable["Reply"]]] = {}
        self.requests: list[dict] = []
        self.base_url = ""

    @classmethod
    async def start(cls) -> "ScriptedServer":
        server = cls()
        server._server = await asyncio.start_server(server._handle, host="127.0.0.1", port=0)
        port = server._server.sockets[0].getsockname()[1]
        server.base_url = f"http://127.0.0.1:{port}"
        return server

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        # 关掉仍连着的客户端，避免测试结束时留下悬挂连接
        for task in asyncio.all_tasks():
            if task is not asyncio.current_task() and task.get_name().startswith("scripted-conn-"):
                task.cancel()

    def on(self, path: str, handler: Callable[[dict, dict], Awaitable["Reply"]]) -> None:
        self._routes[path] = handler

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asyncio.current_task().set_name("scripted-conn-")
        try:
            while True:
                request_line = await reader.readline()
                if not request_line:
                    return
                method, path, _version = request_line.decode().split(" ", 2)
                headers: dict[str, str] = {}
                while True:
                    header_line = await reader.readline()
                    if header_line in (b"\r\n", b"\n", b""):
                        break
                    name, _, value = header_line.decode().partition(":")
                    headers[name.strip().lower()] = value.strip()
                body = b""
                length = int(headers.get("content-length", "0"))
                while len(body) < length:
                    body += await reader.read(length - len(body))
                self.requests.append({"method": method, "path": path, "headers": headers, "body": body})
                handler = self._routes.get(path)
                if handler is None:
                    _write_response(writer, 404, {"error": {"message": f"no route for {path}"}})
                    continue
                parsed = json.loads(body) if body else {}
                reply = await handler(parsed, headers)
                await reply.send(writer)
                if reply.close_after:
                    # 模拟上游半途断开：发完手头的数据就真的关连接。不关的话客户端只看到
                    # 数据停了、看不到 EOF，会一直等到读超时——那测到的是「挂住」而不是「断开」
                    try:
                        await writer.drain()
                    except ConnectionError:
                        pass
                    return
        except (asyncio.CancelledError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


def _write_response(writer: asyncio.StreamWriter, status: int, payload: dict, headers: dict | None = None) -> None:
    body = json.dumps(payload).encode()
    lines = [f"HTTP/1.1 {status} X", "content-type: application/json", f"content-length: {len(body)}"]
    for name, value in (headers or {}).items():
        lines.append(f"{name}: {value}")
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + body)


class Reply:
    """一个待发送的响应。``send`` 负责按脚本把它写到连接上。

    ``close_after`` 为真时，发完后关闭连接（模拟上游半途断开或一次性连接）。
    """

    def __init__(self, sender: Callable[[asyncio.StreamWriter], Awaitable[None]], *, close_after: bool = False) -> None:
        self._sender = sender
        self.close_after = close_after

    async def send(self, writer: asyncio.StreamWriter) -> None:
        await self._sender(writer)


def _sse_head(writer: asyncio.StreamWriter, request_id: str | None) -> None:
    headers = ["HTTP/1.1 200 OK", "content-type: text/event-stream", "cache-control: no-cache", "connection: close"]
    if request_id:
        headers.append(f"x-request-id: {request_id}")
    writer.write(("\r\n".join(headers) + "\r\n\r\n").encode())


def _sse_line(chunk: dict | str) -> bytes:
    data = chunk if isinstance(chunk, str) else json.dumps(chunk)
    return f"data: {data}\n\n".encode()


def _delta_chunk(delta: dict, finish_reason: str | None = None) -> dict:
    return {"id": "chatcmpl-x", "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


def _usage_chunk(prompt: int, completion: int, cached: int | None = None) -> dict:
    usage: dict = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return {"id": "chatcmpl-x", "choices": [], "usage": usage}


def json_completion(
    *, content: str = "回答", ttfb: float = 0.0, usage: dict | None = None, reasoning: str | None = None
) -> Reply:
    """非流式响应：等 ``ttfb`` 秒后一次性回完整 JSON。"""
    message: dict = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning

    async def send(writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(ttfb)
        payload = {
            "id": "chatcmpl-x",
            "object": "chat.completion",
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        }
        if usage is not None:
            payload["usage"] = usage
        _write_response(writer, 200, payload)

    return Reply(send)


def json_completion_with_message(message: dict, *, finish_reason: str = "stop", usage: dict | None = None) -> Reply:
    """非流式响应，message 整个由调用方给（可带 tool_calls）。"""

    async def send(writer: asyncio.StreamWriter) -> None:
        payload = {
            "id": "chatcmpl-x",
            "object": "chat.completion",
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        }
        if usage is not None:
            payload["usage"] = usage
        _write_response(writer, 200, payload)

    return Reply(send)


_UNSET = object()


def sse(
    *,
    ttfb: float,
    texts: list[str],
    interval: float = 0.0,
    usage=_UNSET,
    reasoning: list[str] | None = None,
    include_done: bool = True,
    truncate_after: int | None = None,
    error_at: str | None = None,
    request_id: str | None = "req-1",
    role_frame_lead: float = 0.0,
) -> Reply:
    """流式响应：等 ``ttfb`` 秒发首个内容块，之后每块间隔 ``interval`` 秒。

    - ``texts``：文本增量块；``reasoning``：思考增量块（在文本之前发送）。
    - ``usage``：末尾 usage chunk 的 usage 对象。不传 = 带一个默认的；显式传 ``None``
      = 不发 usage chunk（覆盖「上游没报 usage」这条路径）。
    - ``include_done=False``：不发 ``[DONE]`` 就关连接，模拟上游半途断开。
    - ``truncate_after=N``：发完第 N 块内容后直接断开连接。
    - ``error_at``：在该位置发一个内嵌 error 的 chunk。
    - ``role_frame_lead``：开场的 role 帧（只有 role、没有内容）比首个内容块早到多少秒。

    前三种提前结束都会真的关闭连接（``close_after``），客户端才会立刻看到 EOF。
    """
    usage_payload = _usage_chunk(1000, 8)["usage"] if usage is _UNSET else usage
    cuts_early = (not include_done) or truncate_after is not None or error_at is not None

    async def send(writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(ttfb)
        _sse_head(writer, request_id)
        # role 帧不是内容：默认它紧跟首内容块同时到达；要验证「它不抢跑」就把它提前
        writer.write(_sse_line(_delta_chunk({"role": "assistant", "content": ""})))
        await writer.drain()
        if role_frame_lead:
            await asyncio.sleep(role_frame_lead)
        blocks: list[dict] = []
        for piece in reasoning or []:
            blocks.append(_delta_chunk({"reasoning_content": piece}))
        for text in texts:
            blocks.append(_delta_chunk({"content": text}))
        for sent, block in enumerate(blocks):
            if error_at is not None and sent == int(error_at):
                writer.write(_sse_line({"error": {"message": "engine exploded", "code": "boom"}}))
                await writer.drain()
                return
            if truncate_after is not None and sent >= truncate_after:
                return
            writer.write(_sse_line(block))
            await writer.drain()
            if interval:
                await asyncio.sleep(interval)
        writer.write(_sse_line(_delta_chunk({}, finish_reason="stop")))
        if usage_payload is not None:
            writer.write(_sse_line({"id": "chatcmpl-x", "choices": [], "usage": usage_payload}))
        await writer.drain()
        if include_done:
            writer.write(_sse_line("[DONE]"))
            await writer.drain()

    return Reply(send, close_after=cuts_early)


def sse_tool_call(
    *,
    call_id: str = "call_1",
    name: str = "search_files",
    arguments: str = '{"query": "login"}',
    argument_pieces: int = 3,
    finish_reason: str = "tool_calls",
    usage: dict | None = None,
    request_id: str | None = "req-1",
) -> Reply:
    """流式的一次工具调用，分片形状照真实引擎（vLLM）的样子：

    首片带 ``index / id / type / function.name``，``arguments`` 为空串；后续片同一个
    ``index``、只有 ``function.arguments`` 的增量；收尾帧 ``finish_reason="tool_calls"``。
    ``arguments`` 被切成 ``argument_pieces`` 段依次发出。
    """
    pieces = _split_arguments(arguments, argument_pieces)

    async def send(writer: asyncio.StreamWriter) -> None:
        _sse_head(writer, request_id)
        writer.write(_sse_line(_delta_chunk({"role": "assistant", "content": ""})))
        writer.write(
            _sse_line(
                _delta_chunk(
                    {
                        "tool_calls": [
                            {"index": 0, "id": call_id, "type": "function", "function": {"name": name, "arguments": ""}}
                        ]
                    }
                )
            )
        )
        for piece in pieces:
            writer.write(_sse_line(_delta_chunk({"tool_calls": [{"index": 0, "function": {"arguments": piece}}]})))
        writer.write(_sse_line(_delta_chunk({}, finish_reason=finish_reason)))
        if usage is not None:
            writer.write(_sse_line({"id": "chatcmpl-x", "choices": [], "usage": usage}))
        writer.write(_sse_line("[DONE]"))
        await writer.drain()

    return Reply(send)


def _split_arguments(text: str, pieces: int) -> list[str]:
    """把参数文本尽量均分成若干段（至少每段 1 个字符），模拟分片到达。"""
    if pieces <= 1 or len(text) <= 1:
        return [text]
    size = max(len(text) // pieces, 1)
    out: list[str] = []
    start = 0
    while start < len(text):
        out.append(text[start : start + size])
        start += size
    return out


def gateway_error(status: int, code: str, message: str, *, delay: float = 0.0) -> Reply:
    """网关风格的错误体 ``{"error": {"code", "message", "type"}}``。"""

    async def send(writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(delay)
        _write_response(writer, status, {"error": {"message": message, "type": "api_error", "code": code}})

    return Reply(send)


def hang(seconds: float) -> Reply:
    """收下请求后既不回响应头也不回数据，挂 ``seconds`` 秒后断开。"""

    async def send(writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(seconds)
        writer.close()

    return Reply(send)


def wrong_content_type() -> Reply:
    """200 但回的是 JSON 而不是事件流。"""

    async def send(writer: asyncio.StreamWriter) -> None:
        _write_response(writer, 200, {"unexpected": "shape"}, headers={"content-type": "application/json"})

    return Reply(send)


def non_json_body() -> Reply:
    """200 但响应体根本不是 JSON（比如中间层回了 HTML 错误页）。"""

    async def send(writer: asyncio.StreamWriter) -> None:
        body = b"<html><body>502 Bad Gateway</body></html>"
        head = "HTTP/1.1 200 X\r\ncontent-type: text/html\r\ncontent-length: %d\r\n\r\n" % len(body)
        writer.write(head.encode() + body)

    return Reply(send)


def monotonic() -> float:
    return time.monotonic()
