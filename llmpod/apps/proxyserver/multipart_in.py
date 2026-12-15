"""multipart 入站读取（transcriptions / translations / images edits / voices）。

使用 Starlette 的 MultiPartParser，超过内存阈值的上传文件暂存磁盘。
解析结束后读取文件字节，以便改写表单和故障重试。

解析产物两件套：
- ``fields: dict[str, str | list[str]]``：普通表单字段（model / language /
  prompt / response_format / stream / timestamp_granularities[] 等），值全按
  字符串收——上游各自按自己的 schema 校验，网关只透传。重复出现时只有
  ``[]`` 后缀字段（OpenAI 数组惯例）聚合为 list，标量字段后值覆盖前值：
  网关按 str 消费 model / name / prompt 等，聚合成 list 会在路由解析与
  估算路径打穿成 500；
- ``files: list[UploadPart]``：文件件（field_name 带方括号原样保留，
  如 ``image[]``）。
"""

from __future__ import annotations

from starlette.formparsers import MultiPartException, MultiPartParser

from llmpod.apps.proxyserver.audio_duration import mp3_duration_seconds, mp4_duration_seconds, ogg_duration_seconds
from llmpod.apps.proxyserver.protocol.base import UploadPart
from llmpod.apps.proxyserver.request_body import BodyTooLargeError, bounded_body


class FormReadError(Exception):
    """multipart 读取失败（缺 boundary / 超限 / 非法编码）。

    ``too_large`` 标记超限（Content-Length 预判或流式累计撞上限），路由层据此
    出 413，其余 400。
    """

    def __init__(self, message: str, *, too_large: bool = False):
        super().__init__(message)
        self.too_large = too_large


def form_reject_parts(e: FormReadError) -> tuple[int, str]:
    """FormReadError → (HTTP 状态, 错误码)：超限 413/body_too_large，其余 400/invalid_form。

    消息取异常文本。推理 multipart 入口与 voices 注册两处调用共用，出参口径
    不各自漂移。
    """
    if e.too_large:
        return 413, "body_too_large"
    return 400, "invalid_form"


async def read_multipart(request, cap: int) -> tuple[dict[str, str | list[str]], list[UploadPart]]:
    """按整包上限读取表单，普通字段仍受解析器的单字段大小限制。"""
    try:
        stream = bounded_body(request, cap)
        if "content-type" not in request.headers:
            raise FormReadError("missing multipart content-type")
        form = await MultiPartParser(headers=request.headers, stream=stream).parse()
    except BodyTooLargeError as e:
        raise FormReadError(str(e), too_large=True) from e
    except (MultiPartException, OSError) as e:
        raise FormReadError(str(e)) from e

    fields: dict[str, str] = {}
    files: list[UploadPart] = []
    try:
        for key, value in form.multi_items():
            if hasattr(value, "read"):
                # UploadFile：starlette 保证解析完成后已 seek(0)；读入内存（上限已由
                # 总字节数把守）——转发侧重建 multipart 需要完整字节
                data = await value.read()
                files.append(
                    UploadPart(
                        field_name=key,
                        filename=value.filename,
                        content_type=value.content_type,
                        data=data,
                    )
                )
            else:
                if key.endswith("[]"):
                    # 数组字段（OpenAI 表单惯例用 [] 后缀声明可重复）：聚合 list
                    existing = fields.get(key)
                    if existing is None:
                        fields[key] = [str(value)]
                    else:
                        existing.append(str(value))
                else:
                    # 标量字段重复出现：后值覆盖（不聚合——网关按 str 消费）
                    fields[key] = str(value)
    finally:
        # spooled 临时文件句柄显式关闭（字节已读入内存，句柄留到 GC 只是拖延）
        await form.close()
    _normalize_stream_flag(fields)
    return fields, files


_TRUTHY_FORM_VALUES = frozenset({"true", "1", "yes", "on"})


def form_loggable(fields: dict[str, str], files: list[UploadPart], *, parse_audio: bool = True) -> dict:
    """multipart 请求体的落账快照形态：字段原样平铺 + 文件只记元信息。

    音频/图片原件不进 BodyStore（几 MB 二进制 gzip 后仍大，且排障时文件内容
    无用——元信息足够定位「传了个什么」）。平铺而非嵌套（``{"form": ...}``）：
    落账体在管道里继续当 payload 用（估算/落账读 prompt、model 等顶层键），
    嵌套会把这些键藏起来。``__files`` 双下划线前缀 = 管道自留键，适配器重建
    上游表单时跳过它（见 protocol.base.multipart_args）。文件元信息带
    ``seconds``（从文件解析的时长），用于按秒预扣与上游无秒数时的结算。
    """
    if not files:
        return dict(fields)
    metas: list[dict] = []
    for f in files:
        meta: dict = {
            "field": f.field_name,
            "filename": f.filename,
            "content_type": f.content_type,
            "size": len(f.data),
        }
        # STT 只读主音频，图片和参考素材不需要扫描整段压缩帧。
        duration = _audio_duration_seconds(f.data) if parse_audio and f.field_name == "file" else None
        if duration is not None:
            meta["seconds"] = duration
        metas.append(meta)
    return {**fields, "__files": metas}


def _audio_duration_seconds(data: bytes) -> float | None:
    """按文件内容解析音频时长（秒），不依赖扩展名或客户端声明的 MIME。"""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return _wav_duration_seconds(data)
    if len(data) >= 4 and data[:4] == b"fLaC":
        return _flac_duration_seconds(data)
    if data.startswith(b"OggS"):
        return ogg_duration_seconds(data)
    if data[4:8] == b"ftyp":
        return mp4_duration_seconds(data)
    return mp3_duration_seconds(data)


def _wav_duration_seconds(data: bytes) -> float | None:
    """WAV：RIFF 块遍历取 fmt 的 byte_rate 与 data 的可用字节数。

    块头 8 字节（4 id + 4 little-endian 尺寸），奇数尺寸块按 RIFF 约定补一字节
    对齐。data 尺寸取声明值与实际余量的较小者（截断文件按实际字节折时长，
    不多计）。fmt 块恒在 data 前（标准文件），两者齐了即停。
    """
    pos = 12
    byte_rate = None
    data_bytes = None
    # 避免上传大量空块造成长时间逐块扫描。
    for _ in range(256):
        if pos + 8 > len(data):
            break
        chunk_id = data[pos : pos + 4]
        chunk_size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        if chunk_id == b"fmt " and chunk_size >= 16:
            # fmt 体布局：格式(2) 声道(2) 采样率(4) 每秒字节数(4) 块对齐(2) 位深(2)
            fmt_body = data[pos + 8 : pos + 24]
            byte_rate = int.from_bytes(fmt_body[8:12], "little")
        elif chunk_id == b"data":
            available = min(chunk_size, len(data) - pos - 8)
            if available > 0:
                data_bytes = available
        if byte_rate is not None and data_bytes is not None:
            break
        pos += 8 + chunk_size + (chunk_size & 1)
    if byte_rate and data_bytes:
        return data_bytes / byte_rate
    return None


def _flac_duration_seconds(data: bytes) -> float | None:
    """FLAC：首个元数据块 STREAMINFO 的采样率与总采样数折时长。

    块头 4 字节（1 类型 + 3 big-endian 长度，类型字节最高位是末块标志）；
    STREAMINFO 体第 10–18 字节打包了采样率（20 位）/声道（3）/位深（5）/
    总采样数（36 位）。流式编码器可能不写总采样数（0 = 未知）。
    """
    pos = 4
    for _ in range(64):
        if pos + 4 > len(data):
            return None
        header = data[pos]
        block_type = header & 0x7F
        length = int.from_bytes(data[pos + 1 : pos + 4], "big")
        if pos + 4 + length > len(data):
            return None
        if block_type == 0 and length == 34:
            info = data[pos + 4 : pos + 22]
            packed = int.from_bytes(info[10:18], "big")
            sample_rate = packed >> 44
            total_samples = packed & ((1 << 36) - 1)
            if sample_rate > 0 and total_samples > 0:
                return total_samples / sample_rate
            return None
        pos += 4 + length
        if header & 0x80:
            break
    return None


def _normalize_stream_flag(fields: dict[str, str]) -> None:
    """``stream`` 字段的文本串归一为 bool（就地改写字段值）。

    multipart 字段值恒为字符串，而管道按 ``bool(payload["stream"])`` 分档超时
    与选转发分支——字符串 ``"false"`` 是真值，会把非流式请求判成流式。归一后
    重建上游表单时按 "true"/"false" 规范值回写（语义等价）。取值集与 pydantic
    的宽松 bool 解析对齐；其余值（非法输入）一律按 False，上游本来也会拒。
    """
    value = fields.get("stream")
    if isinstance(value, str):
        fields["stream"] = value.strip().lower() in _TRUTHY_FORM_VALUES
