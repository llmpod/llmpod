"""OpenAI 图像生成与编辑。按请求的 n 与 size 预扣，按有效成品张数结算，最多 n 张。

JSON、二进制与上游忽略 stream 返回的整包共用一条路径。流式响应只计算终图，
预览和文本增量不算交付。上游 token 用量独立保留供对账。
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
import zlib
from urllib.parse import urlsplit

import httpx

from llmpod.apps.proxyserver.pricing import image_request_count
from llmpod.apps.proxyserver.protocol.base import (
    ForwardResult,
    ProtocolAdapter,
    StreamEvent,
    UploadPart,
    bearer_auth_headers,
    bearer_headers,
    eager_stream,
    face_url,
    json_payload,
    lenient_utf8,
    multipart_args,
    rewrite_model_if_present,
)
from llmpod.apps.proxyserver.snapshot import RouteTarget

_COMPLETED = ("image_generation.completed", "image_edit.completed")
_FAILED = ("error", "image_generation.failed", "image_edit.failed", "image_generation.error", "image_edit.error")
_IMAGE_EVENTS = _COMPLETED + _FAILED + ("image_generation.partial_image", "image_edit.partial_image")


def _images_usage(payload: dict, delivered: int, upstream: object = None) -> dict:
    size = payload.get("size")
    usage = {
        "images": min(delivered, image_request_count(payload)),
        "image_size": size if isinstance(size, str) else "",
    }
    if isinstance(upstream, dict):
        # 上游 token 只用于对账；顶层 token 会影响 Key 配额和 Redis 重建。
        usage["upstream_usage"] = upstream
    return usage


def _is_image(content: bytes, *, file_size: int | None = None) -> bool:
    """检查图像文件标识，整包还检查尾标记。ZIP 只读成员头，不展开整张图。"""
    size = file_size if file_size is not None else len(content)
    if content.startswith(b"\x89PNG\r\n\x1a\n") and content[12:16] == b"IHDR":
        return size >= 57 and (file_size is not None or content.endswith(b"IEND\xae\x42\x60\x82"))
    if content.startswith(b"\xff\xd8\xff"):
        return size >= 16 and (file_size is not None or content.endswith(b"\xff\xd9"))
    if content.startswith((b"GIF87a", b"GIF89a")):
        return size >= 14 and (file_size is not None or content.endswith(b";"))
    return (
        content.startswith(b"RIFF")
        and content[8:12] == b"WEBP"
        and content[12:15] == b"VP8"
        and size == int.from_bytes(content[4:8], "little") + 8
    )


def _count_file_images(content: bytes, limit: int) -> int:
    if not content.startswith(b"PK"):
        return int(_is_image(content))
    count = 0
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            for member in archive.infolist():
                if member.is_dir() or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    continue
                with archive.open(member) as part:
                    count += _is_image(part.read(32), file_size=member.file_size)
                if count >= limit:
                    break
    except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error):
        return 0
    return count


def _has_image(item: object) -> bool:
    if not isinstance(item, dict) or item.get("error") is not None:
        return False
    encoded = item.get("b64_json")
    if isinstance(encoded, str) and encoded:
        try:
            if _is_image(base64.b64decode(encoded, validate=True)):
                return True
        except ValueError:
            pass
    url = item.get("url")
    if isinstance(url, str):
        try:
            ref = urlsplit(url)
            return ref.scheme in ("http", "https") and bool(ref.hostname)
        except ValueError:
            pass
    return False


def _count_images(data: object, seen: set[int]) -> int | None:
    """返回新交付张数。上游重发同一编号记 0，没有任何有效成品则返回 None。"""
    if not isinstance(data, list):
        return None
    count = None
    for item in data:
        if not _has_image(item):
            continue
        if count is None:
            count = 0
        index = item.get("image_index", item.get("index"))
        if type(index) is int and index >= 0:
            if index in seen:
                continue
            seen.add(index)
        count += 1
    return count


async def _image_frames(resp: httpx.Response):
    """SSE 以空行分帧，合并同一事件的多行 data。未结束的尾帧不计交付。"""
    event = ""
    lines = []
    async for line in resp.aiter_lines():
        if not line:
            if lines:
                yield event, "\n".join(lines)
            event, lines = "", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            lines.append(line[5:].lstrip())


def _stream_error(message: str) -> StreamEvent:
    body = {"type": "error", "error": {"message": message, "type": "upstream_error"}}
    return StreamEvent(wire=f"event: error\ndata: {json.dumps(body)}\n\n".encode(), upstream_error=message)


class InvalidImageResponse(ValueError):
    """上游已响应但未交付图像。与 JSON 解析错误同属请求级失败。"""


class ImagesAdapter(ProtocolAdapter):
    """文生图 / 图片编辑适配：generations JSON 入站、edits multipart 入站，响应同构。"""

    protocol = "openai"
    upstream_errors = ProtocolAdapter.upstream_errors + (InvalidImageResponse,)
    # 图片 SSE 无 [DONE] 尾哨兵（终态信号是 ``*.completed`` 事件）：靠
    # finish_reason 帧证明正常完成，未见即按中断计
    requires_terminal_event = True

    def __init__(self, *, face_path: str):
        self._face_path = face_path
        # edits 面的引擎端点是表单端点（Form/File 参数）：恒走表单转发——含
        # 「只有远程 URL 引用、无文件件」的形态（data dict + 空 files 清单
        # 退化 urlencoded，FastAPI 引擎对两种编码都解析）。generations 恒 JSON
        self._form_face = face_path.endswith("/edits")

    async def forward(
        self,
        client: httpx.AsyncClient,
        target: RouteTarget,
        *,
        alias_name: str,
        payload: dict,
        passthrough_headers: dict[str, str] | None = None,
        files: list[UploadPart] | None = None,
    ) -> ForwardResult:
        url = face_url(target, self._face_path)
        body = dict(payload)
        body["model"] = target.served_model
        # vllm_xargs 是 vLLM 私有扩展口（调用方自定义模型 API），不透传
        body.pop("vllm_xargs", None)
        if self._form_face or files:
            headers = bearer_auth_headers(target.api_key)
            request_args = multipart_args(body, files)
        else:
            headers = bearer_headers(target.api_key)
            request_args = {"content": json_payload(body)}
        request = client.build_request("POST", url, **request_args, headers=headers)
        resp = await client.send(request, stream=True)
        content_type = resp.headers.get("content-type", "")
        mime = content_type.partition(";")[0].strip().lower()
        if resp.is_success and self.is_streaming(payload) and mime == "text/event-stream":
            return await eager_stream(self._stream_images_sse(resp, payload, alias_name))

        # 上游可能忽略 stream，按真实响应形态校验、改写、结算。
        try:
            await resp.aread()
        finally:
            await resp.aclose()
        resp.raise_for_status()
        if mime == "application/json" or mime.endswith("+json"):
            try:
                dumped = resp.json()
            except (ValueError, RecursionError) as exc:
                raise InvalidImageResponse("invalid upstream image JSON") from exc
            if not isinstance(dumped, dict) or dumped.get("error") is not None:
                raise InvalidImageResponse("upstream image response failed")
            count = _count_images(dumped.get("data"), set())
            if not count:
                raise InvalidImageResponse("no image in upstream response")
            usage = _images_usage(payload, count, dumped.get("usage"))
            if "model" in dumped:
                return ForwardResult(body=rewrite_model_if_present(dumped, alias_name), usage=usage)
            # 多 MB 的 b64_json 不需改写时保留原始字节。
            return ForwardResult(raw=resp.content, raw_content_type=content_type, usage=usage)
        # file 模式：二进制（单图或 zip）——Content-Disposition 随体透传
        count = _count_file_images(resp.content, image_request_count(payload))
        if not count:
            raise InvalidImageResponse("invalid upstream image file")
        raw_headers: dict[str, str] = {}
        disposition = resp.headers.get("content-disposition")
        if disposition:
            raw_headers["content-disposition"] = disposition
        return ForwardResult(
            raw=resp.content,
            raw_content_type=content_type or "application/octet-stream",
            raw_headers=raw_headers or None,
            usage=_images_usage(payload, count),
        )

    async def _stream_images_sse(self, resp: httpx.Response, payload: dict, alias_name: str):
        """官方 completed 与 vLLM-Omni image.edit.chunk 终图累加，预览不参与结算。"""
        delivered = 0
        seen: set[int] = set()
        try:
            async for event, data in _image_frames(resp):
                if data.strip() == "[DONE]":
                    yield StreamEvent(wire=b"data: [DONE]\n\n")
                    return
                try:
                    parsed = json.loads(data)
                except (ValueError, RecursionError):
                    parsed = None
                if not isinstance(parsed, dict):
                    yield _stream_error("invalid upstream image event")
                    return
                parsed = rewrite_model_if_present(parsed, alias_name)
                etype = parsed.get("type") or event
                if event in _IMAGE_EVENTS and etype != event and (event in _COMPLETED or etype in _COMPLETED):
                    yield _stream_error("conflicting upstream image event type")
                    return
                if event and not parsed.get("type"):
                    parsed["type"] = event
                # 官方流有的只发 type，有的同时发 event。保留扩展事件原有形态。
                if not event and etype in _IMAGE_EVENTS:
                    event = etype
                prefix = f"event: {event}\n" if event else ""
                wire = lenient_utf8(f"{prefix}data: {json.dumps(parsed, ensure_ascii=False)}\n\n")
                if (
                    event in _FAILED
                    or etype in _FAILED
                    or parsed.get("error") is not None
                    or parsed.get("object") == "error"
                ):
                    yield StreamEvent(wire=wire, upstream_error=str(parsed.get("error") or etype or "error"))
                    return
                terminal = etype in _COMPLETED or (etype == "image" and parsed.get("object") == "image.edit.chunk")
                if not terminal:
                    yield StreamEvent(wire=wire)
                    continue
                count = _count_images(parsed.get("data") or [parsed], seen)
                if count is None:
                    yield _stream_error("no image in upstream completion")
                    return
                delivered += count
                yield StreamEvent(
                    wire=wire,
                    finish_reason="stop",
                    usage=_images_usage(payload, delivered, parsed.get("usage")),
                )
        finally:
            await resp.aclose()


def get_images_client(api_base: str | None = None, api_key: str | None = None) -> httpx.AsyncClient:
    """共享 images 连接池（httpx 按 origin 池化，与 openai 面同池）。"""
    return ImagesAdapter.get_client(api_base, api_key)
