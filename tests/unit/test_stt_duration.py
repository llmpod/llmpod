"""转写、翻译经 multipart 元信息计算时长，按时长预扣与结算。"""

import struct
from decimal import Decimal

import pytest

from llmpod.apps.proxyserver.multipart_in import form_loggable
from llmpod.apps.proxyserver.pricing import estimate_cost, stt_settle_seconds
from llmpod.apps.proxyserver.protocol.base import UploadPart
from llmpod.apps.proxyserver.snapshot import RouteEntry
from llmpod.config.operations import OPENAI_AUDIO_TRANSLATIONS


def _audio(data: bytes) -> dict:
    part = UploadPart(field_name="file", filename="sample.mp3", content_type="audio/mpeg", data=data)
    return form_loggable({"model": "asr"}, [part])


def _mp3(header: bytes, length: int) -> bytes:
    # MPEG-1 Layer III 48 kHz 单声道。125 个静音帧另附一个 Info 元数据帧。
    info = b"\xff\xfb\x94\xc0" + bytes(17) + b"Info" + bytes.fromhex("00000001 0000007d")
    # Lavc 扩展中的编码延迟 576 和尾部填充 576，各占 12 位。
    info += b"Lavc63.1." + bytes(12) + bytes.fromhex("240240")
    return info.ljust(384, b"\0") + header.ljust(length, b"\0") * 125


@pytest.mark.parametrize(
    "header,length",
    [(b"\xff\xfb\x14\xc0", 96), (b"\xff\xfb\x94\xc0", 384), (b"\xff\xfb\xd4\xc0", 768)],
    ids=["32kbps", "128kbps", "256kbps"],
)
def test_gapless_mp3_rate_does_not_change_billed_duration(header, length):
    entry = RouteEntry(
        route_id=1,
        name="asr",
        status="published",
        input_price_per_mtok=None,
        output_price_per_mtok=None,
        stt_price_per_second=Decimal("0.01"),
    )
    payload = _audio(_mp3(header, length))
    assert estimate_cost(entry, OPENAI_AUDIO_TRANSLATIONS, payload) == Decimal("0.02976")
    assert stt_settle_seconds(OPENAI_AUDIO_TRANSLATIONS, None, payload) == (2.976, "media")


def test_non_stt_requests_and_secondary_parts_skip_audio_timing():
    data = _mp3(b"\xff\xfb\x94\xc0", 384)
    main = UploadPart(field_name="file", filename="clip", content_type="audio/mpeg", data=data)
    other = UploadPart(field_name="reference", filename="clip", content_type="audio/mpeg", data=data)
    assert "seconds" not in form_loggable({}, [main], parse_audio=False)["__files"][0]
    assert "seconds" not in form_loggable({}, [other])["__files"][0]


def test_mpeg2_vbr_uses_complete_frames_and_skips_id3_tags():
    # MPEG-2 Layer III 24 kHz，576 个采样点/帧，32、80 kbps 混合，第二帧带 padding。
    frames = b"\xff\xf3\x44\xc0".ljust(96, b"\0") + b"\xff\xf3\x96\xc0".ljust(241, b"\0")
    tag = b"ID3\x04\x00\x00\x00\x00\x01\x00" + bytes(128)
    tail = b"TAG" + bytes(125)
    meta = _audio(tag + frames * 20 + tail)["__files"][0]
    assert meta["seconds"] == 0.96


def test_mp3_does_not_charge_a_declared_frame_count_or_incomplete_frame():
    mp3 = _mp3(b"\xff\xfb\x94\xc0", 384).replace(bytes.fromhex("0000007d"), b"\xff" * 4)
    assert _audio(mp3)["__files"][0]["seconds"] == 2.976
    for broken in (mp3[:-1], mp3[:4], b"ID3" + b"\xff" * 11, b"\xff\xfb\xf4\xc0" * 50):
        assert "seconds" not in _audio(broken)["__files"][0]


def test_truncated_flac_and_overlong_wave_header_do_not_supply_billing_seconds():
    # STREAMINFO 需要完整 34 字节。只剩采样数，不能据此信任时长。
    flac = b"fLaC\x80\x00\x00\x22" + bytes(10) + ((16000 << 44) | 32000).to_bytes(8, "big")
    fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
    chunks = (b"JUNK" + bytes(4)) * 4096 + fmt + b"data" + struct.pack("<I", 3200) + bytes(3200)
    wave = b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks
    for unsupported in (flac, wave):
        assert "seconds" not in _audio(unsupported)["__files"][0]


def _ogg_page(flags: int, position: int, index: int, body: bytes, serial: int = 42) -> bytes:
    return b"OggS\x00" + struct.pack("<BQIII", flags, position, serial, index, 0) + bytes([1, len(body)]) + body


@pytest.mark.parametrize(
    "ident,position",
    [
        (b"OpusHead" + struct.pack("<BBHIHB", 1, 1, 312, 16000, 0, 0), 48312),
        (b"\x01vorbis" + struct.pack("<IBI", 0, 1, 44100) + bytes(14), 44100),
    ],
)
def test_ogg_counts_audio_granules_and_removes_preskip(ident, position):
    start = _ogg_page(2, 0, 0, ident)
    end = _ogg_page(4, position, 1, bytes(32))
    assert _audio(start + end)["__files"][0]["seconds"] == 1
    assert "seconds" not in _audio(start + end[:-1])["__files"][0]
    assert "seconds" not in _audio(start + _ogg_page(4, position, 1, b"data", serial=24))["__files"][0]


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


@pytest.mark.parametrize("version", [0, 1])
def test_m4a_selects_presentation_time_of_single_audio_track(version):
    # mvhd/tkhd 用相同的电影时间基，版本 1 的时间戳和时长为 64 位。
    prefix = bytes([version]) + bytes(11 + 8 * version)
    width = 4 + 4 * version
    mvhd = _box(b"mvhd", prefix + struct.pack(">I", 1000) + (9000).to_bytes(width, "big") + bytes(80))

    def track(kind: bytes, length: int) -> bytes:
        tkhd = _box(b"tkhd", prefix + bytes(8) + length.to_bytes(width, "big") + bytes(60))
        media = _box(b"mdia", _box(b"hdlr", bytes(8) + kind + bytes(12)))
        return _box(b"trak", tkhd + media)

    front = _box(b"ftyp", b"M4A " + bytes(4)) + _box(b"mdat", bytes(4096))
    video = track(b"vide", 9000)
    audio = track(b"soun", 1536)
    clip = front + _box(b"moov", mvhd + video + audio)
    assert _audio(clip)["__files"][0]["seconds"] == 1.536
    for bad in (clip[:-2], front + _box(b"moov", mvhd + video), front + _box(b"moov", mvhd + audio * 2)):
        assert "seconds" not in _audio(bad)["__files"][0]
