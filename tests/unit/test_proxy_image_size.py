"""自动尺寸结算只读取文件头，截断或无有效宽高时留给计费侧估算。"""

import struct

import pytest

from llmpod.apps.proxyserver.image_size import header_size, normalized_size


@pytest.mark.parametrize(
    "header",
    [
        b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 1536, 1024),
        b"GIF89a" + struct.pack("<HH", 1536, 1024),
        b"\xff\xd8\xff\xe1\x00\x06EXIF\xff\xc2\x00\x08\x08" + struct.pack(">HHB", 1024, 1536, 0),
        b"RIFF....WEBPVP8X" + bytes(8) + (1535).to_bytes(3, "little") + (1023).to_bytes(3, "little"),
        b"RIFF....WEBPVP8L....\x2f" + struct.pack("<I", (1023 << 14) | 1535),
        b"RIFF....WEBPVP8 .......\x9d\x01\x2a" + struct.pack("<HH", 1536, 1024),
    ],
)
def test_header_dimensions(header):
    assert header_size(header) == "1536x1024"
    assert header_size(header[:-1]) == ""


def test_invalid_or_automatic_dimensions():
    assert normalized_size(" 01536X1024 ") == "1536x1024"
    for value in (None, "auto", "1024x0", "-1x2", "4x", "1" * 5000 + "x1", [123, 456]):
        assert normalized_size(value) == ""
    assert header_size(b"\xff\xd8\xff\xe1\x00\x00\xff\xc0" + bytes(16)) == ""
