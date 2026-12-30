"""One bidirectional binary WebSocket, one h2 state machine.

All state changes happen on the event loop without yielding. Only _write() writes
to the socket. The connection window is returned as soon as a bounded stream
buffer accepts bytes, in batches. Stream credit follows consumption by the HTTP peer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterable, Awaitable, Buffer, Callable
from contextlib import suppress
from dataclasses import dataclass

import httpx
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.errors import ErrorCodes
from h2.events import (
    ConnectionTerminated,
    DataReceived,
    RemoteSettingsChanged,
    RequestReceived,
    ResponseReceived,
    StreamEnded,
    StreamReset,
    WindowUpdated,
)
from h2.exceptions import H2Error
from h2.settings import SettingCodes

from llmpod.utils.async_cleanup import finish_cleanup

log = logging.getLogger(__name__)
DRAIN_TIMEOUT_SECONDS = 15
PROBE_SLOTS = 2
MAX_STREAMS = 2048 + PROBE_SLOTS
WINDOW = 256 * 1024
FRAME_SIZE = 64 * 1024
MAX_HEADERS = 32768
MAX_MESSAGE = 2 * 1024 * 1024
MAX_PENDING_CONTROL = MAX_MESSAGE
Headers = list[tuple[bytes, bytes]]


class Unavailable(httpx.ConnectError):
    """The request was never submitted to the engine. Selection may safely try another endpoint."""


class TunnelBusy(Unavailable):
    """Local or remote capacity exhausted before submission."""


class TunnelBadRequest(ValueError):
    """The operation was rejected by the node before contacting the engine."""


class TunnelDisconnected(httpx.RemoteProtocolError):
    """The shared link failed after submission. Never replay or blame the engine."""


@dataclass
class BufferBudget:
    """Shared by all sessions in one gateway. Admission and release never yield."""

    limit: int
    used: int = 0

    def check(self, request: httpx.Request, body: bytes | None) -> int:
        # Reserve space for the incoming stream window, in-flight frames,
        # headers in both directions and any upload held by the HTTP adapter.
        upload = len(body) if body is not None else 0
        if body is None:
            length = request.headers.get("content-length", "")
            if length.isdecimal() and len(length) <= 19:
                upload = int(length)
        size = WINDOW + 2 * FRAME_SIZE + 2 * MAX_HEADERS + upload
        if self.used + size > self.limit:
            raise TunnelBusy("数据隧道缓冲区已满")
        return size


class _TunnelResponse(httpx.Response):
    """Drop HTTPX's stream → response reference as soon as a stream ends.

    Otherwise a completed upload and its entire response wait for cyclic GC.
    Buffered reads still use the response's cached content after close.
    """

    async def aclose(self) -> None:
        try:
            await super().aclose()
        finally:
            self.stream = httpx.ByteStream(b"")


class Stream(httpx.AsyncByteStream):
    def __init__(self, session: Session, sid: int):
        self.session = session
        self.sid = sid
        self.reservation = 0
        self.headers: Headers = []
        self.head_ready = asyncio.Event()
        self.refused = False
        self.response_started = False
        self._waiter: asyncio.Future[bool] | None = None
        self._read_timer: asyncio.TimerHandle | None = None
        self._read_deadline = 0.0
        self.pending: bytes | bytearray = b""
        self.eof = False
        self.error: str | None = None
        self.worker: asyncio.Task | None = None
        self.read_timeout: float | None = None

    def _notify_reader(self) -> None:
        if self._waiter is not None and not self._waiter.done():
            self._waiter.set_result(True)

    def _cancel_timer(self) -> None:
        if self._read_timer is not None:
            self._read_timer.cancel()
            self._read_timer = None

    def _read_timeout(self, scheduled: float) -> None:
        # Keep one timer across SSE reads. If the consumer is paused between
        # reads, let it lapse. Only a later read can require a new deadline.
        self._read_timer = None
        if self._waiter is None or self._waiter.done():
            return
        # call_at can fire one clock tick early. Never rearm the same deadline.
        if scheduled < self._read_deadline:
            loop = asyncio.get_running_loop()
            if loop.time() < self._read_deadline:
                self._read_timer = loop.call_at(self._read_deadline, self._read_timeout, self._read_deadline)
                return
        # Return a result so concurrent cancellation cannot orphan an exception.
        self._waiter.set_result(False)

    def fail(self, reason: str):
        self.error = reason
        self.head_ready.set()
        self._cancel_timer()
        self._notify_reader()
        if blocked := self.session.blocked.get(self.sid):
            blocked.set()
        if self.worker and self.worker is not asyncio.current_task() and not self.worker.cancelling():
            self.worker.cancel()

    def check(self):
        if self.refused:
            raise TunnelBusy("节点拒绝接收新请求")
        if self.error:
            if self.session.closed:
                raise TunnelDisconnected(self.error)
            raise httpx.RemoteProtocolError(self.error)

    def frame_credit(self) -> int:
        conn = self.session.conn
        return min(conn.local_flow_control_window(self.sid), conn.max_outbound_frame_size, FRAME_SIZE)

    async def __aiter__(self):
        consumed = 0
        while True:
            self.check()
            if self._waiter is not None:
                raise httpx.StreamConsumed()
            if self.pending:
                block, self.pending = bytes(self.pending), b""
                yield block
                consumed += len(block)
                if consumed >= WINDOW // 2 and not self.eof and not self.error:
                    with suppress(H2Error):
                        self.session.conn.increment_flow_control_window(consumed, self.sid)
                    consumed = 0
                    await self.session.flush()
            elif self.eof:
                break
            else:
                loop = asyncio.get_running_loop()
                self._waiter = loop.create_future()
                if self.read_timeout is not None:
                    self._read_deadline = loop.time() + self.read_timeout
                    if self._read_timer is None:
                        self._read_timer = loop.call_at(self._read_deadline, self._read_timeout, self._read_deadline)
                try:
                    if not await self._waiter:
                        raise httpx.ReadTimeout("隧道响应超时")
                except BaseException:
                    self._cancel_timer()
                    raise
                finally:
                    self._waiter = None

    async def send_buffered_response(self, headers: Headers, body: bytes) -> None:
        """Send a complete small response in one write when flow control allows."""
        self.check()
        conn = self.session.conn
        conn.send_headers(self.sid, headers, end_stream=not body)
        self.response_started = True
        if body:
            if len(body) > self.frame_credit():
                await self.session.flush()
                await self.send(httpx.ByteStream(body))
                return
            conn.send_data(self.sid, body, end_stream=True)
        await self.session.flush()

    async def start_response(self, headers: Headers, read_nowait: Callable[[int], bytes] | None = None) -> None:
        """Flush streaming headers immediately, including any bytes already available within credit."""
        self.check()
        conn = self.session.conn
        conn.send_headers(self.sid, headers)
        self.response_started = True
        if read_nowait is not None:
            credit = self.frame_credit()
            if credit > 0:
                first = read_nowait(credit)
                if first:
                    conn.send_data(self.sid, first)
        await self.session.flush()

    async def send(self, body: AsyncIterable[bytes]):
        conn = self.session.conn
        async for chunk in body:
            # SSE frames usually fit in one DATA frame. Keep the bytes intact
            # and let the shared writer yield to the other active streams.
            self.check()
            if chunk and len(chunk) <= self.frame_credit():
                conn.send_data(self.sid, chunk)
                await self.session.flush()
                continue
            view = memoryview(chunk)
            while view:
                self.check()
                size = min(self.frame_credit(), len(view))
                if size <= 0:
                    blocked = self.session.blocked[self.sid] = asyncio.Event()
                    try:
                        await blocked.wait()
                    finally:
                        self.session.blocked.pop(self.sid, None)
                    continue
                conn.send_data(self.sid, bytes(view[:size]))
                view = view[size:]
                await self.session.flush()
        conn.end_stream(self.sid)
        await self.session.flush()

    def release_buffer(self):
        if self.reservation:
            self.session.buffer_budget.used -= self.reservation
            self.reservation = 0

    async def aclose(self):
        self.release_buffer()
        session = self.session
        removed = session.remove(self.sid)
        if self.error is None:
            self.fail("stream closed")
        if removed is None:
            return
        with suppress(H2Error):
            session.conn.reset_stream(self.sid, error_code=8)
        if not session.closed:
            await session.flush()


class _TunnelConnection(H2Connection):
    """Avoid scanning all h2 streams for every request in a burst.

    During HEADERS admission h2 compares the count with MAX_CONCURRENT_STREAMS.
    Even including closed and opposite-direction streams, len(streams) below
    the limit proves there is room. At the limit always ask h2 for an exact
    count. Its scan also prunes closed streams, so run it at least every 64
    admissions. Outside admission the public counters remain exact.
    """

    _admitting = False
    _since_scan = 0

    def _below_limit(self, limit: int) -> bool:
        self._since_scan += 1
        if self._since_scan < 64 and len(self.streams) < limit:
            return True
        self._since_scan = 0
        return False

    @property
    def open_outbound_streams(self) -> int:
        if self._admitting and self._below_limit(self.remote_settings.max_concurrent_streams):
            return len(self.streams)
        return super().open_outbound_streams

    @property
    def open_inbound_streams(self) -> int:
        if self._admitting and self._below_limit(self.local_settings.max_concurrent_streams):
            return len(self.streams)
        return super().open_inbound_streams

    def send_headers(self, *args, **kwargs):
        self._admitting = True
        try:
            return super().send_headers(*args, **kwargs)
        finally:
            self._admitting = False

    @property
    def pending_bytes(self) -> int:
        # h2 4.x exposes only a destructive read. Inspect the length here to
        # bound control replies without copying or reordering queued frames.
        return len(self._data_to_send)

    def receive_data(self, data: Buffer):
        self._admitting = True
        try:
            return super().receive_data(data)
        finally:
            self._admitting = False


class Session:
    def __init__(
        self,
        read: Callable[[], Awaitable[bytes]],
        write: Callable[[bytes], Awaitable[None]],
        handler: Callable[[Stream], Awaitable[None]] | None = None,
        *,
        active: set[Stream] | None = None,
        buffer_budget: BufferBudget | None = None,
        active_probes: set[Stream] | None = None,
        limit: int = 2048,
        node_limit: int = 1024,
        response_window_mib: int = 1,
    ):
        self.read = read
        self.write = write
        self.handler = handler
        self.conn = _TunnelConnection(config=H2Configuration(client_side=handler is None))
        self.streams: dict[int, Stream] = {}
        self.blocked: dict[int, asyncio.Event] = {}
        self.active = active if active is not None else set()
        self.buffer_budget = buffer_budget
        self.active_probes = active_probes if active_probes is not None else set()
        self.limit = limit
        self.node_limit = node_limit
        # Bound how much old SSE data can queue ahead of a new first token.
        # Keep the larger upload window for e.g. audio and image requests.
        self._receive_window = (16 if handler is not None else response_window_mib) * 1024 * 1024
        self.probes: set[int] = set()
        self.received = 0
        self._pending_control = 0
        self.tasks: set[asyncio.Task] = set()
        self.ready = asyncio.Event()
        self.closed = False
        self.draining = False
        self.writer: asyncio.Task | None = None
        self._write_done: asyncio.Event
        self.reader: asyncio.Task | None = None

    def remove(self, sid):
        stream = self.streams.pop(sid, None)
        if stream:
            stream.release_buffer()
            if sid in self.probes:
                self.probes.remove(sid)
                self.active_probes.discard(stream)
            self.active.discard(stream)
        return stream

    async def _write(self, data: bytes):
        try:
            # Draining h2 in slices copies the entire unsent tail on each call.
            # Drain once, then split into bounded WS messages without reordering.
            while data:
                for start in range(0, len(data), WINDOW):
                    async with asyncio.timeout(15):
                        await self.write(data[start : start + WINDOW])
                data = self.conn.data_to_send()
                self._pending_control = 0
        except Exception as exc:
            self.close()
            raise TunnelDisconnected("数据隧道发送失败") from exc

    def _start_write(self) -> asyncio.Task | None:
        # One writer per connection. Cancelling a caller must not interrupt a
        # socket write that may include frames from unrelated streams.
        if self.closed:
            raise TunnelDisconnected("数据隧道已关闭")
        writer = self.writer
        if not writer or writer.done():
            # Most received DATA frames do not require a control reply.
            data = self.conn.data_to_send()
            self._pending_control = 0
            if not data:
                return
            writer = self.writer = asyncio.create_task(self._write(data))
            done = self._write_done = asyncio.Event()
            writer.add_done_callback(lambda _: done.set())
        return writer

    async def flush(self):
        writer = self._start_write()
        if writer is None:
            return
        # Share one completion callback across all streams. Each waiter keeps
        # its own batch's result even if another writer starts before it wakes.
        await self._write_done.wait()
        # A caller cancellation interrupts wait() above. Cancellation of the
        # shared writer during teardown is a transport failure for every waiter.
        if writer.cancelled():
            self.close()
            raise TunnelDisconnected("数据隧道发送中断")
        writer.result()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.ready.clear()
        for stream in self.streams.values():
            # A complete response may still be buffered for a slow HTTP client.
            # On the node, EOF only means the request upload finished.
            if self.handler is None and stream.eof:
                continue
            stream.fail("数据隧道断开")
        if self.reader and self.reader is not asyncio.current_task() and not self.reader.cancelling():
            self.reader.cancel()

    async def drain(self, timeout: float):
        if self.closed:
            return
        self.draining = True
        with suppress(TimeoutError, httpx.HTTPError, H2Error):
            self.conn.update_settings({SettingCodes.MAX_CONCURRENT_STREAMS: 0})
            async with asyncio.timeout(timeout):
                await self.flush()
                while self.streams and not self.closed:
                    await asyncio.sleep(0.05)
        self.close()

    async def run(self):
        self.reader = asyncio.current_task()
        try:
            self.conn.initiate_connection()
            self.conn.update_settings(
                {
                    SettingCodes.MAX_CONCURRENT_STREAMS: MAX_STREAMS,
                    SettingCodes.INITIAL_WINDOW_SIZE: WINDOW,
                    SettingCodes.MAX_FRAME_SIZE: FRAME_SIZE,
                    SettingCodes.MAX_HEADER_LIST_SIZE: MAX_HEADERS,
                    SettingCodes.ENABLE_PUSH: 0,
                }
            )
            # Connection credit is returned on receipt, independent of stream
            # readers. Keep the aggregate wire window bounded as concurrency grows.
            self.conn.increment_flow_control_window(self._receive_window - 65535)
            await self.flush()
            while not self.closed:
                if self.ready.is_set():
                    data = await self.read()
                else:
                    async with asyncio.timeout(10):
                        data = await self.read()
                if not isinstance(data, bytes) or not data or len(data) > MAX_MESSAGE:
                    raise httpx.RemoteProtocolError("无效的数据隧道消息")
                # PING ACK, SETTINGS ACK and other automatic control replies
                # have no h2 flow control. Count just the reader's output.
                before = self.conn.pending_bytes
                for event in self.conn.receive_data(data):
                    self._handle(event)
                self._pending_control += self.conn.pending_bytes - before
                if self._pending_control > MAX_PENDING_CONTROL:
                    raise TunnelDisconnected("数据隧道控制帧积压")
                # Never wait for socket writes here. Both peers may be blocked
                # on a full send buffer while the other still has data to read.
                # Producers still await flush() after each frame.
                self._start_write()
                await asyncio.sleep(0)
        finally:
            self.close()
            # Cancelling the reader while gather() waits would cancel its
            # children again, possibly halfway through HTTP connection return.
            await finish_cleanup(self._finish_workers())

    async def _finish_workers(self) -> None:
        tasks = list(self.tasks)
        if self.writer:
            tasks.append(self.writer)
        for task in tasks:
            # close() or a peer reset may have started cleanup already.
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for stream in self.streams.values():
            # A completed response can still be held by a slow downstream.
            if not stream.eof or stream.error:
                stream.release_buffer()
        self.active_probes.difference_update(self.streams.values())
        self.active.difference_update(self.streams.values())
        self.streams.clear()
        self.probes.clear()

    def _handle(self, event):
        if isinstance(event, ConnectionTerminated):
            raise httpx.RemoteProtocolError("数据隧道协议终止")
        if isinstance(event, (WindowUpdated, RemoteSettingsChanged)):
            if isinstance(event, RemoteSettingsChanged):
                if self.conn.remote_settings.max_concurrent_streams == 0:
                    self.draining = True
                self.ready.set()
            if sid := getattr(event, "stream_id", None):
                if blocked := self.blocked.get(sid):
                    blocked.set()
            else:
                for blocked in self.blocked.values():
                    blocked.set()
            return
        sid = getattr(event, "stream_id", None)
        if isinstance(event, RequestReceived):
            if not self.handler or self.draining or len(self.streams) >= MAX_STREAMS:
                self.conn.reset_stream(sid, error_code=ErrorCodes.REFUSED_STREAM)
                return
            stream = self.streams[sid] = Stream(self, sid)
            stream.headers = event.headers
            self._spawn(stream, lambda: self.handler(stream), server=True)
            return
        if isinstance(event, DataReceived):
            # Return connection credit even for late data on a cancelled stream.
            # Keep this independent of application reads on any one stream.
            self.received += event.flow_controlled_length
            if self.received >= WINDOW:
                self.conn.increment_flow_control_window(self.received)
                self.received = 0
        stream = self.streams.get(sid)
        if not stream:
            return
        if isinstance(event, ResponseReceived):
            stream.headers = event.headers
            stream.head_ready.set()
        elif isinstance(event, DataReceived):
            if event.data:
                if not stream.pending:
                    stream.pending = event.data
                else:
                    if isinstance(stream.pending, bytes):
                        stream.pending = bytearray(stream.pending)
                    stream.pending.extend(event.data)
                stream._notify_reader()
            padding = event.flow_controlled_length - len(event.data)
            if padding:
                with suppress(H2Error):
                    self.conn.increment_flow_control_window(padding, sid)
        elif isinstance(event, StreamEnded):
            stream.eof = True
            stream._cancel_timer()
            stream._notify_reader()
        elif isinstance(event, StreamReset):
            self.remove(sid)
            # Only a peer refusal before response headers guarantees non-submission.
            stream.refused = (
                self.handler is None
                and event.remote_reset
                and event.error_code == ErrorCodes.REFUSED_STREAM
                and not stream.head_ready.is_set()
            )
            stream.fail("对端取消数据流")

    def _spawn(self, stream, work, *, server=False):
        async def run():
            try:
                await work()
            except Exception as exc:
                log.debug("h2 stream %d failed: %s", stream.sid, type(exc).__name__)
                if server and not stream.response_started and not stream.error:
                    with suppress(httpx.HTTPError, H2Error):
                        if isinstance(exc, httpx.PoolTimeout):
                            # The node could not acquire an engine connection.
                            self.conn.reset_stream(stream.sid, error_code=ErrorCodes.REFUSED_STREAM)
                        elif isinstance(exc, TunnelBadRequest):
                            await stream.send_buffered_response([(b":status", b"400")], b"")
                        elif isinstance(exc, (httpx.ConnectError, httpx.TimeoutException)):
                            # Reserved transport metadata is never copied from engine responses.
                            timeout = isinstance(exc, httpx.TimeoutException)
                            headers = [
                                (b":status", b"504" if timeout else b"502"),
                                (b"x-llmpod-engine-error", type(exc).__name__.encode()),
                            ]
                            await stream.send_buffered_response(headers, b"")
                stream.fail("上游传输失败")
            finally:
                if server or stream.error:
                    with suppress(httpx.HTTPError):
                        await stream.aclose()

        task = stream.worker = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def request(self, request: httpx.Request, instance_id: str, *, probe=False):
        if not self.ready.is_set() or self.draining:
            raise Unavailable("节点数据通道未就绪")
        # Older nodes advertise only 64 streams. Respect the peer even when
        # the proxy has a higher configured budget.
        capacity = min(self.node_limit + PROBE_SLOTS, self.conn.remote_settings.max_concurrent_streams)
        node_reserve = global_reserve = 0
        if not probe:
            # Active probes already occupy their reserved slots, including on other nodes.
            node_reserve = max(0, PROBE_SLOTS - len(self.probes))
            global_reserve = max(0, min(16, self.limit // 8) - len(self.active_probes))
        if len(self.active) >= self.limit - global_reserve or len(self.streams) >= capacity - node_reserve:
            raise TunnelBusy("数据隧道并发已满")
        headers = [
            (b":method", request.method.encode()),
            (b":scheme", b"http"),
            (b":authority", b"engine"),
            (b":path", request.url.raw_path),
            (b"x-instance-id", instance_id.encode()),
        ]
        headers.extend((k.lower(), v) for k, v in request.headers.raw if k.lower() in REQUEST_HEADERS)
        if sum(len(k) + len(v) + 32 for k, v in headers) > MAX_HEADERS:
            raise Unavailable("隧道请求头过大")
        # In-memory HTTPX requests (including ordinary chat JSON) can fit the
        # whole upload in one write. Never read a streaming upload in advance.
        try:
            body = request.content
        except httpx.RequestNotRead:
            body = None
        reservation = self.buffer_budget.check(request, body) if self.buffer_budget else 0
        try:
            sid = self.conn.get_next_available_stream_id()
            self.conn.send_headers(sid, headers, end_stream=body == b"")
        except H2Error as exc:
            raise Unavailable("无法创建隧道流") from exc
        stream = self.streams[sid] = Stream(self, sid)
        if self.buffer_budget:
            self.buffer_budget.used += reservation
            stream.reservation = reservation
        if probe:
            self.probes.add(sid)
            self.active_probes.add(stream)
        self.active.add(stream)
        stream.read_timeout = request.extensions.get("timeout", {}).get("read")
        try:
            inline = body is not None and (not body or len(body) <= stream.frame_credit())
            if inline and body:
                self.conn.send_data(sid, body, end_stream=True)
            await self.flush()
            if not inline:
                stream.check()
                self._spawn(stream, lambda: stream.send(request.stream))
            async with asyncio.timeout(stream.read_timeout):
                await stream.head_ready.wait()
            stream.check()
            fields = dict(stream.headers)
            status = int(fields[b":status"])
            if status in (502, 504) and b"x-llmpod-engine-error" in fields:
                error = _ENGINE_ERRORS.get(fields[b"x-llmpod-engine-error"])
                if error:
                    raise error("节点连接引擎失败", request=request)
            return _TunnelResponse(
                status, headers=[(k, v) for k, v in stream.headers if not k.startswith(b":")], stream=stream
            )
        except BaseException as exc:
            await stream.aclose()
            if isinstance(exc, TimeoutError):
                raise httpx.ReadTimeout("隧道首包超时") from exc
            raise


_ENGINE_ERRORS = {
    b"ConnectError": httpx.ConnectError,
    b"ConnectTimeout": httpx.ConnectTimeout,
    b"ReadTimeout": httpx.ReadTimeout,
    b"WriteTimeout": httpx.WriteTimeout,
    b"TimeoutException": httpx.TimeoutException,
}


REQUEST_HEADERS = {
    b"content-type",
    b"content-length",
    b"accept",
    b"accept-encoding",
    b"content-encoding",
    b"x-request-id",
    b"anthropic-version",
    b"anthropic-beta",
    b"openai-beta",
}
