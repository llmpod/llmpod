"""图片计费的尺寸来源。只读取文件头，不解码像素或访问图片 URL。"""

from __future__ import annotations

import re
import struct

MAX_HEADER_BYTES = 65536


def normalized_size(value: object) -> str:
    """只接受正整数宽高，空串表示自动或未知尺寸。"""
    if isinstance(value, str) and (match := re.fullmatch(r"([0-9]{1,9})[xX]([0-9]{1,9})", value.strip())):
        width, height = map(int, match.groups())
        if width and height:
            return f"{width}x{height}"
    return ""


def _jpeg_size(data: bytes) -> tuple[int, int]:
    # 跳过 APP、EXIF 等变长段，仅读取 SOF 中的宽高。
    pos = 2
    end = min(len(data), MAX_HEADER_BYTES)
    while pos + 4 <= end and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:
            pos += 1
            continue
        length = int.from_bytes(data[pos + 2 : pos + 4], "big")
        if marker in (0xDA, 0xD9) or length < 2 or pos + 2 + length > end:
            break
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC) and length >= 8:
            height, width = struct.unpack_from(">HH", data, pos + 5)
            return width, height
        pos += 2 + length
    return 0, 0


def header_size(data: bytes) -> str:
    """调用方已校验文件标识。ZIP 成员仅传入受限长度的头部。"""
    if data.startswith(b"\x89PNG") and len(data) >= 24:
        width, height = struct.unpack_from(">II", data, 16)
    elif data.startswith(b"GIF") and len(data) >= 10:
        width, height = struct.unpack_from("<HH", data, 6)
    elif data.startswith(b"\xff\xd8"):
        width, height = _jpeg_size(data)
    elif data[12:16] == b"VP8X" and len(data) >= 30:
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
    elif data[12:16] == b"VP8L" and data[20:21] == b"\x2f" and len(data) >= 25:
        bits = int.from_bytes(data[21:25], "little")
        width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    elif data[12:16] == b"VP8 " and data[23:26] == b"\x9d\x01\x2a" and len(data) >= 30:
        w, h = struct.unpack_from("<HH", data, 26)
        width, height = w & 0x3FFF, h & 0x3FFF
    else:
        return ""
    return normalized_size(f"{width}x{height}")
