"""JSON 和 multipart 共用的整包上限，含字段、文件和编码开销。"""

from __future__ import annotations

from collections.abc import AsyncIterator

from starlette.formparsers import MultiPartException
from starlette.requests import Request

from llmpod.apps.proxyserver.encoding import parse_wire_json


class BodyTooLargeError(MultiPartException):
    """让 Starlette 在累计超限时也关闭已创建的上传临时文件。"""


def bounded_body(request: Request, cap: int) -> AsyncIterator[bytes]:
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError:
        declared = 0
    if declared > cap:
        raise BodyTooLargeError(f"request body too large (max {cap} bytes)")

    return _counted_chunks(request, cap)


async def _counted_chunks(request: Request, cap: int) -> AsyncIterator[bytes]:
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > cap:
            raise BodyTooLargeError(f"request body too large (max {cap} bytes)")
        yield chunk


async def read_json_bounded(request: Request, cap: int) -> dict:
    buf = bytearray()
    async for chunk in bounded_body(request, cap):
        buf.extend(chunk)
    return parse_wire_json(buf)
