"""Exercise the h2 body reader without sockets or an upstream engine."""

import asyncio

import httpx
import pytest
from h2.events import DataReceived, StreamEnded, StreamReset

from llmpod.tunnel.h2_session import Session, Stream


@pytest.fixture
def stream():
    wire = asyncio.Queue()
    session = Session(wire.get, wire.put)
    stream = session.streams[1] = Stream(session, 1)
    session.active.add(stream)
    stream.read_timeout = 30
    return stream


def deliver(stream, data):
    stream.session._handle(DataReceived(stream_id=stream.sid, data=data, flow_controlled_length=len(data)))


async def start_read(reader):
    task = asyncio.create_task(anext(reader))
    await asyncio.sleep(0)
    assert not task.done()
    return task


@pytest.mark.parametrize("timeout", [0, 0.01])
async def test_no_data_times_out_without_cancelling_caller(stream, timeout):
    stream.read_timeout = timeout
    deliver(stream, b"buffered")
    reader = aiter(stream)
    assert await anext(reader) == b"buffered"
    async with asyncio.timeout(1):
        with pytest.raises(httpx.ReadTimeout, match="隧道响应超时"):
            await anext(reader)
    assert not asyncio.current_task().cancelling()
    assert stream._waiter is stream._read_timer is None


async def test_next_read_reuses_timer_and_extends_deadline(stream):
    reader = aiter(stream)
    first = await start_read(reader)
    timer = stream._read_timer
    old_deadline = stream._read_deadline
    deliver(stream, b"first")
    assert await asyncio.wait_for(first, 1) == b"first"
    await asyncio.sleep(0.02)
    second = await start_read(reader)
    assert stream._read_timer is timer
    assert stream._read_deadline > old_deadline

    # Simulate both timer callbacks without waiting 30 seconds. Even if the
    # clock rounds down, the same deadline must never be scheduled twice.
    timer.cancel()
    stream._read_timeout(old_deadline)
    assert stream._read_timer is not timer
    assert not stream._waiter.done()
    stream._read_timer.cancel()
    stream._read_timeout(stream._read_deadline)
    with pytest.raises(httpx.ReadTimeout):
        await asyncio.wait_for(second, 1)
    assert stream._waiter is stream._read_timer is None


async def test_slow_consumer_does_not_spend_the_next_read_timeout(stream):
    stream.read_timeout = 0.01
    reader = aiter(stream)
    first = await start_read(reader)
    deliver(stream, b"first")
    assert await asyncio.wait_for(first, 1) == b"first"
    await asyncio.sleep(0.05)
    assert stream._waiter is stream._read_timer is None

    second = await start_read(reader)
    deliver(stream, b"next")
    deliver(stream, b" chunk")
    stream.session._handle(StreamEnded(stream_id=stream.sid))
    assert await asyncio.wait_for(second, 1) == b"next chunk"
    with pytest.raises(StopAsyncIteration):
        await anext(reader)
    assert stream._waiter is stream._read_timer is None


async def test_disconnect_keeps_the_tail_of_a_complete_response(stream):
    reader = aiter(stream)
    deliver(stream, b"first")
    assert await anext(reader) == b"first"
    deliver(stream, b"tail")
    stream.session._handle(StreamEnded(stream_id=stream.sid))
    stream.session.close()
    assert [chunk async for chunk in reader] == [b"tail"]


@pytest.mark.parametrize("signal", ["cancel", "cancel_after_timeout", "eof", "reset", "disconnect"])
async def test_waiting_reader_releases_timer_on_exit(stream, signal):
    task = await start_read(aiter(stream))
    timer = stream._read_timer
    if signal.startswith("cancel"):
        if signal == "cancel_after_timeout":
            timer.cancel()
            stream._read_timeout(stream._read_deadline)
        task.cancel()
        expected = asyncio.CancelledError
    elif signal == "eof":
        stream.session._handle(StreamEnded(stream_id=stream.sid))
        expected = StopAsyncIteration
    else:
        if signal == "reset":
            stream.session._handle(StreamReset(stream_id=stream.sid))
        else:
            stream.session.close()
        expected = httpx.RemoteProtocolError
    with pytest.raises(expected):
        await asyncio.wait_for(task, 1)
    assert timer.cancelled()
    assert stream._waiter is stream._read_timer is None


@pytest.mark.parametrize("detached", [False, True])
@pytest.mark.parametrize("timeout", [None, 30])
async def test_close_wakes_reader_even_without_timeout_or_registration(stream, timeout, detached):
    stream.read_timeout = timeout
    task = await start_read(aiter(stream))
    timer = stream._read_timer
    assert (timer is None) == (timeout is None)
    if detached:
        stream.session.remove(stream.sid)
    await stream.aclose()
    await stream.aclose()
    with pytest.raises(httpx.RemoteProtocolError, match="stream closed"):
        await asyncio.wait_for(task, 1)
    assert timer is None or timer.cancelled()
    assert stream._waiter is stream._read_timer is None
    assert not stream.session.active and not stream.session.streams


async def test_concurrent_reader_cannot_take_buffered_bytes_from_waiter(stream):
    first = await start_read(aiter(stream))
    deliver(stream, b"first")
    with pytest.raises(httpx.StreamConsumed):
        await anext(aiter(stream))
    assert await asyncio.wait_for(first, 1) == b"first"
    timer = stream._read_timer
    await stream.aclose()
    assert timer.cancelled()
    assert stream._waiter is stream._read_timer is None
