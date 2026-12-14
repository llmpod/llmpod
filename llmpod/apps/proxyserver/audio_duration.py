"""按帧头和容器时间戳解析压缩音频时长，不解码音频、不启动外部进程。"""

from __future__ import annotations


def _mp4_boxes(parent: memoryview) -> dict[bytes, list[memoryview]]:
    """仅遍历当前层，限制每层块数，跳过媒体内容时不复制大块数据。"""
    boxes: dict[bytes, list[memoryview]] = {}
    pos = 0
    for _ in range(256):
        if pos + 8 > len(parent):
            break
        size = int.from_bytes(parent[pos : pos + 4], "big")
        kind = bytes(parent[pos + 4 : pos + 8])
        header = 8
        if size == 1:
            header = 16
            size = int.from_bytes(parent[pos + 8 : pos + 16], "big")
        elif size == 0:
            size = len(parent) - pos
        if size < header or pos + size > len(parent):
            break
        boxes.setdefault(kind, []).append(parent[pos + header : pos + size])
        pos += size
    return boxes if pos == len(parent) else {}


def mp4_duration_seconds(data: bytes) -> float | None:
    """M4A / MP4 单音轨播放时长。tkhd 已计入剪辑和编码器延迟，时间基取 mvhd。"""
    root = _mp4_boxes(memoryview(data))
    if not any(root.get(b"mdat", [])) or b"moof" in root:
        return None
    try:
        (moov,) = root[b"moov"]
        movie = _mp4_boxes(moov)
        (mvhd,) = movie[b"mvhd"]
        if b"mvex" in movie or mvhd[0] not in (0, 1):
            return None
        start = 12 + 8 * mvhd[0]
        if len(mvhd) < start + 4:
            return None
        scale = int.from_bytes(mvhd[start : start + 4], "big")
        duration = None
        for track in movie[b"trak"]:
            boxes = _mp4_boxes(track)
            (mdia,) = boxes[b"mdia"]
            (handler,) = _mp4_boxes(mdia)[b"hdlr"]
            if handler[8:12] != b"soun":
                continue
            (tkhd,) = boxes[b"tkhd"]
            if duration is not None or tkhd[0] not in (0, 1):
                return None
            start = 20 + 8 * tkhd[0]
            width = 4 + 4 * tkhd[0]
            if len(tkhd) < start + width:
                return None
            duration = int.from_bytes(tkhd[start : start + width], "big")
            if duration == (1 << (8 * width)) - 1:  # 时长未知
                return None
        return duration / scale if duration and scale else None
    except (KeyError, ValueError, IndexError):  # 必要块缺失、重复或截断
        return None


def ogg_duration_seconds(data: bytes) -> float | None:
    """单流 Ogg Opus / Vorbis。只读首尾页，链式、复用或截断流不推算。"""
    if len(data) < 28 or not data.startswith(b"OggS\x00\x02"):
        return None
    # 首个标识包独占起始页。末页最多有 255 个段，每段最多 255 字节。
    start = 27 + data[26]
    first_end = start + sum(data[27:start])
    last = data.rfind(b"OggS\x00", max(first_end, len(data) - (27 + 255 + 255 * 255)))
    if last < 0 or last + 27 > len(data) or not (data[last + 5] & 4):
        return None
    if data[14:18] != data[last + 14 : last + 18]:
        return None
    body = last + 27 + data[last + 26]
    if body + sum(data[last + 27 : body]) != len(data):
        return None
    position = int.from_bytes(data[last + 6 : last + 14], "little", signed=True)
    if first_end >= start + 19 and data.startswith(b"OpusHead", start):
        # RFC 7845 §4.3 播放位置固定按 48 kHz 计，和编码前输入采样率无关。
        position -= int.from_bytes(data[start + 10 : start + 12], "little")
        rate = 48_000
    elif first_end >= start + 30 and data.startswith(b"\x01vorbis", start):
        rate = int.from_bytes(data[start + 12 : start + 16], "little")
    else:
        return None
    return position / rate if rate and position > 0 else None


# MPEG Layer III 帧头的码率索引。0 是自由码率，15 保留，均不能据此定位下一帧。
_MPEG1_KBPS = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MPEG2_KBPS = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)


def _mp3_trim(first_frame: bytes, *, mpeg1: bool, samples: int) -> int:
    """首帧若为 Xing/Info 元数据帧，去掉该帧以及编码器记录的首尾填充。"""
    mono = first_frame[3] >> 6 == 3
    side_info_size = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
    pos = 4 + side_info_size
    if first_frame[pos : pos + 4] not in (b"Xing", b"Info"):
        return 0
    flags = int.from_bytes(first_frame[pos + 4 : pos + 8], "big")
    # 跳过帧数、文件字节数、定位表、质量；计费只数文件中实际存在的完整帧。
    pos += 8 + sum(size for bit, size in ((1, 4), (2, 4), (4, 100), (8, 4)) if flags & bit)
    if pos + 24 <= len(first_frame) and first_frame[pos : pos + 4] in (b"LAME", b"Lavc", b"Lavf"):
        packed = int.from_bytes(first_frame[pos + 21 : pos + 24], "big")
        return samples + (packed >> 12) + (packed & 0xFFF)
    return samples


def mp3_duration_seconds(data: bytes) -> float | None:
    """MP3 按完整帧计时，支持 MPEG-1、2、2.5 的定码率和变码率文件。

    只读帧头，每次至少前进 24 字节，内存为常数。非法或截断的帧序列无法确定
    时长，避免用文件长度、首帧码率或不可信的 Xing 声明帧数直接计费。
    """
    start = 0
    if data.startswith(b"ID3"):
        # ID3v2 的标签长度为 4 个 7-bit 字节，不包含 10 字节标签头与可选尾。
        if len(data) < 10 or any(b & 0x80 for b in data[6:10]):
            return None
        a, b, c, d = data[6:10]
        start = 10 + (a << 21 | b << 14 | c << 7 | d)
        if data[3] == 4 and data[5] & 0x10:
            start += 10
    if start + 4 > len(data) or data[start] != 0xFF or data[start + 1] & 0xE6 != 0xE2:
        return None
    version = data[start + 1] >> 3 & 3
    rate_index = data[start + 2] >> 2 & 3
    if version == 1 or rate_index == 3:
        return None
    rate = (44100, 48000, 32000)[rate_index] >> (0 if version == 3 else 1 if version == 2 else 2)
    samples = 1152 if version == 3 else 576
    bitrates = _MPEG1_KBPS if version == 3 else _MPEG2_KBPS
    sizes = tuple(kbps * samples * 125 // rate for kbps in bitrates)
    sync = data[start + 1] & 0xFE  # 忽略可选 CRC 标志
    end = len(data) - 128 if len(data) >= 128 and data[-128:-125] == b"TAG" else len(data)
    pos = start
    count = 0
    trim = 0
    while pos + 4 <= end:
        flags = data[pos + 2]
        size = sizes[flags >> 4]
        if not size or data[pos] != 0xFF or data[pos + 1] & 0xFE != sync or flags >> 2 & 3 != rate_index:
            return None
        pos += size + (flags >> 1 & 1)  # padding bit
        if count == 0:
            trim = _mp3_trim(data[start:pos], mpeg1=version == 3, samples=samples)
        count += 1
    if pos != end or count < 2 or count * samples <= trim:
        return None
    return (count * samples - trim) / rate
