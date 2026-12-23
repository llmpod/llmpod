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
from dataclasses import replace
from urllib.parse import urlsplit

import httpx

from llmpod.apps.proxyserver.image_size import MAX_HEADER_BYTES, header_size, normalized_size
from llmpod.apps.proxyserver.pricing import image_request_count
from llmpod.core.encoding import parse_wire_json
from llmpod.apps.proxyserver.protocol.base import (
    ForwardResult,
    ProtocolAdapter,
    StreamEvent,
    UploadPart,
    bearer_auth_headers,
    bearer_headers,
    eager_stream,
    face_url,
    iter_sse_frames,
    json_payload,
    lenient_utf8,
    multipart_args,
    rewrite_model_if_present,
)
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.config.settings import settings

_COMPLETED = ("image_generation.completed", "image_edit.completed")
_FAILED = ("error", "image_generation.failed", "image_edit.failed", "image_generation.error", "image_edit.error")
_IMAGE_EVENTS = _COMPLETED + _FAILED + ("image_generation.partial_image", "image_edit.partial_image")

# SGLang diffusion 的 SamplingParams 只认这几个 quality 词（含别名）；OpenAI 风格的
# standard/hd/auto/low/medium 会触发上游 ValueError → 500 → 网关归一成 502。网关在
# 转发给 sglang 前剔除不认识的取值，让引擎用自身默认（lossless）。
_SGLANG_QUALITY_LEVELS = frozenset({"exact", "lossless", "high", "extra-high"})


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


def _item_size(item: object, default: str) -> str | None:
    """None 表示无有效成品，空串表示有成品但尺寸未知。"""
    if not isinstance(item, dict) or item.get("error") is not None:
        return None
    size = normalized_size(item.get("size")) or default
    encoded = item.get("b64_json")
    if isinstance(encoded, str) and encoded:
        try:
            content = base64.b64decode(encoded, validate=True)
            if _is_image(content):
                return size or header_size(content)
        except ValueError:
            pass
    url = item.get("url")
    if isinstance(url, str):
        try:
            ref = urlsplit(url)
            if ref.scheme in ("http", "https") and ref.hostname:
                return size
        except ValueError:
            pass
    return None


def has_image(item: object) -> bool:
    return _item_size(item, "") is not None


def _strip_file_path(payload: dict) -> dict:
    """剔除上游回传的容器内路径（data[*].file_path 与事件顶层 file_path）。"""
    changed = False
    out = dict(payload)
    if "file_path" in out:
        out.pop("file_path")
        changed = True
    data = out.get("data")
    if isinstance(data, list):
        items = []
        for item in data:
            if isinstance(item, dict) and "file_path" in item:
                item = {k: v for k, v in item.items() if k != "file_path"}
                changed = True
            items.append(item)
        if changed:
            out["data"] = items
    return out if changed else payload


class _ImageDelivery:
    """按终图累计用量。只在请求未指定明确尺寸时按实际尺寸分组。"""

    def __init__(self, payload: dict):
        self.limit = image_request_count(payload)
        self.count = 0
        self.seen: set[int] = set()
        size = payload.get("size")
        self.raw_size = size if isinstance(size, str) else ""
        self.request_size = normalized_size(size)
        self.sizes: dict[str, int] = {}

    def _add(self, size: str):
        self.count += 1
        if not self.request_size:
            self.sizes[size] = self.sizes.get(size, 0) + 1

    def add_batch(self, data: object, size: object) -> bool:
        """重发同一编号是有效完成事件，但不重复计费。"""
        if not isinstance(data, list):
            return False
        default = self.request_size or normalized_size(size)
        valid = False
        for item in data:
            actual = _item_size(item, default)
            if actual is None:
                continue
            valid = True
            if self.count >= self.limit:
                break
            index = item.get("image_index", item.get("index"))
            if type(index) is int and index >= 0:
                if index in self.seen:
                    continue
                self.seen.add(index)
            self._add(actual)
        return valid

    def add_file(self, content: bytes) -> bool:
        if not content.startswith(b"PK"):
            if not _is_image(content):
                return False
            self._add(self.request_size or header_size(content))
            return True
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                for member in archive.infolist():
                    if member.is_dir() or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        continue
                    with archive.open(member) as part:
                        head = part.read(32)
                        if not _is_image(head, file_size=member.file_size):
                            continue
                        if not self.request_size and head.startswith(b"\xff\xd8"):
                            head += part.read(MAX_HEADER_BYTES - len(head))
                    self._add(self.request_size or header_size(head))
                    if self.count >= self.limit:
                        break
        except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error):
            return False
        return self.count > 0

    def usage(self, upstream: object = None) -> dict:
        usage = {"images": self.count, "image_size": self.raw_size}
        if self.sizes:
            usage["image_sizes"] = self.sizes.copy()
        if isinstance(upstream, dict):
            # 上游 token 只用于对账，不能覆盖按终图统计的字段。
            usage["upstream_usage"] = upstream
        return usage


def _stream_error(message: str) -> StreamEvent:
    body = {"type": "error", "error": {"message": message, "type": "upstream_error"}}
    return StreamEvent(wire=f"event: error\ndata: {json.dumps(body)}\n\n".encode(), upstream_error=message)


class InvalidImageResponse(ValueError):
    """上游已响应但未交付图像。与 JSON 解析错误同属请求级失败。"""


class ImageResponseTooLarge(Exception):
    """上游图像响应超过平台允许的最大字节数（我方判据，不是上游拒绝）。"""


class ImagesAdapter(ProtocolAdapter):
    """文生图 / 图片编辑适配：generations JSON 入站、edits multipart 入站，响应同构。"""

    protocol = "openai"
    upstream_errors = ProtocolAdapter.upstream_errors + (InvalidImageResponse, ImageResponseTooLarge)
    # 响应体上限：32 MiB。b64 编码后单张 1024² PNG 约 1–3 MB，n 较大时线性增长。
    # 写成模块常量而非设置项：当前没有按部署调参的需求，可配置会多一个无人改的旋钮。
    max_response_bytes = 32 * 1024 * 1024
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
        if target.engine_type == "sglang":
            # sglang 词表与 OpenAI 不同，剔除不认识的取值，缺省走引擎默认（lossless）。
            value = body.get("quality")
            if not (isinstance(value, str) and value.strip().lower() in _SGLANG_QUALITY_LEVELS):
                body.pop("quality", None)
            # SGLang 缺省 response_format=url，但平台以 --output-path "" 禁用落盘且未配
            # 云存储，缺省值必然 400（url requires cloud storage）。客户端（在线调试）不传
            # response_format 时按 OpenAI 惯例期望拿到图，这里补 b64_json。
            if "response_format" not in body:
                body["response_format"] = "b64_json"
        # vLLM-Omni 编辑端点认 mask_image；保留官方 mask，追加同内容别名文件件
        if (
            self._form_face
            and files
            and "mask_image" not in body
            and not any(f.field_name == "mask_image" for f in files)
        ):
            files = [
                *files,
                *(
                    replace(f, field_name="mask_image", filename=f.filename or f.field_name)
                    for f in files
                    if f.field_name == "mask"
                ),
            ]
        if self._form_face or files:
            headers = bearer_auth_headers(target.api_key)
            request_args = multipart_args(body, files)
        else:
            headers = bearer_headers(target.api_key)
            request_args = {"content": json_payload(body)}
        # 只覆盖本次图片请求的读/写超时，让网关先判定超时，避免误触发端点熔断。
        # 编辑面是 multipart 上传（最大 64MiB），经 tailscale relay/慢链路写请求体也会
        # 超过通用 write 超时（30s）→ 被错归为 504 upstream_timeout；图片面统一放宽。
        timeout = httpx.Timeout(client.timeout)
        timeout.read = timeout.write = settings.upstream_image_timeout + 30.0
        request = client.build_request("POST", url, **request_args, headers=headers, timeout=timeout)
        resp = await client.send(request, stream=True)
        content_type = resp.headers.get("content-type", "")
        mime = content_type.partition(";")[0].strip().lower()
        declared = resp.headers.get("content-length", "")
        # 压缩响应的 Content-Length 是传输大小，按实际解压结果判限。
        if "content-encoding" not in resp.headers and declared.isdecimal() and int(declared) > self.max_response_bytes:
            await resp.aclose()
            raise ImageResponseTooLarge(f"image response content-length {declared} exceeds {self.max_response_bytes}")
        if resp.is_success and self.is_streaming(payload) and mime == "text/event-stream":
            return await eager_stream(self._stream_images_sse(resp, payload, alias_name))

        # 上游可能忽略 stream，按真实响应形态校验、改写、结算。
        try:
            with io.BytesIO() as buffer:
                async for chunk in self._bounded_bytes(resp):
                    buffer.write(chunk)
                content = buffer.getvalue()
        finally:
            await resp.aclose()
        if not resp.is_success:
            # 保留上游错误原文，供拒绝原因解析与日志记录。
            httpx.Response(
                resp.status_code, request=request, headers={"content-type": content_type}, content=content
            ).raise_for_status()
        delivery = _ImageDelivery(payload)
        if mime == "application/json" or mime.endswith("+json"):
            try:
                dumped = parse_wire_json(content)
            except (ValueError, RecursionError) as exc:
                raise InvalidImageResponse("invalid upstream image JSON") from exc
            if not isinstance(dumped, dict) or dumped.get("error") is not None:
                raise InvalidImageResponse("upstream image response failed")
            if not delivery.add_batch(dumped.get("data"), dumped.get("size")):
                raise InvalidImageResponse("no image in upstream response")
            usage = delivery.usage(dumped.get("usage"))
            stripped = _strip_file_path(dumped)
            if stripped is not dumped:
                return ForwardResult(body=rewrite_model_if_present(stripped, alias_name), usage=usage)
            if "model" in dumped:
                return ForwardResult(body=rewrite_model_if_present(dumped, alias_name), usage=usage)
            # 多 MB 的 b64_json 不需改写时保留原始字节。
            return ForwardResult(raw=content, raw_content_type=content_type, usage=usage)
        # file 模式：二进制（单图或 zip）——Content-Disposition 随体透传
        if not delivery.add_file(content):
            raise InvalidImageResponse("invalid upstream image file")
        raw_headers: dict[str, str] = {}
        disposition = resp.headers.get("content-disposition")
        if disposition:
            raw_headers["content-disposition"] = disposition
        return ForwardResult(
            raw=content,
            raw_content_type=content_type or "application/octet-stream",
            raw_headers=raw_headers or None,
            usage=delivery.usage(),
        )

    async def _bounded_bytes(self, resp: httpx.Response):
        """按解压后的实际字节计数，分块响应和 SSE 共用同一上限。"""
        size = 0
        async for chunk in resp.aiter_bytes():
            size += len(chunk)
            if size > self.max_response_bytes:
                raise ImageResponseTooLarge(f"image response body exceeds {self.max_response_bytes} bytes")
            yield chunk

    async def _stream_images_sse(self, resp: httpx.Response, payload: dict, alias_name: str):
        """官方 completed 与 vLLM-Omni image.edit.chunk 终图累加，预览不参与结算。"""
        delivery = _ImageDelivery(payload)
        # 在 SSE 解析器拼接长行之前检查大小。字节已解压，避免再次应用上游的 Content-Encoding。
        bounded = httpx.Response(200, content=self._bounded_bytes(resp))
        started = False
        try:
            async for event, data in iter_sse_frames(bounded):
                started = True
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
                parsed = _strip_file_path(parsed)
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
                if not delivery.add_batch(parsed.get("data") or [parsed], parsed.get("size")):
                    yield _stream_error("no image in upstream completion")
                    return
                yield StreamEvent(
                    wire=wire,
                    finish_reason="stop",
                    usage=delivery.usage(parsed.get("usage")),
                )
        except ImageResponseTooLarge as exc:
            if not started:
                raise
            yield _stream_error(str(exc))
        finally:
            await resp.aclose()


def get_images_client(api_base: str | None = None, api_key: str | None = None) -> httpx.AsyncClient:
    """共享 images 连接池（httpx 按 origin 池化，与 openai 面同池）。"""
    return ImagesAdapter.get_client(api_base, api_key)
