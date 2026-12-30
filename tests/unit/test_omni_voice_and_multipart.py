"""multipart 入站读取与音色域函数纯逻辑测试。

覆盖：表单重复键聚合（``timestamp_granularities[]``）、``stream`` 字符串归一、
落账快照形态（``__files`` 元信息）、音色三级解析的顺序与守卫、speech 入参的
``voice``/``speaker``/dict 三条路、consent 代填值格式、文生图计费张数的
int/数字串两形态、voices 定向端点的优先级选择。HTTP 层契约在 test_proxy_omni.py（集成）。
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from llmpod.apps.proxyserver.multipart_in import FormReadError, form_loggable, form_reject_parts
from llmpod.apps.proxyserver.pricing import image_request_count
from llmpod.apps.proxyserver.protocol.base import UploadPart
from llmpod.apps.proxyserver.voice import (
    VoiceError,
    consent_placeholder,
    generate_engine_name,
    generate_platform_id,
    invalidate_voice_cache,
    looks_like_engine_name,
    resolve_voice,
    speech_voice_argument,
)
from llmpod.config.operations import OPENAI_AUDIO_SPEECH, OPENAI_CHAT
from tests.integration._fakes import FakeSession


@pytest.fixture(autouse=True)
def _clean_voice_cache():
    """音色解析的进程缓存是模块级单例：每用例前清空，用例间互不渗透。"""
    invalidate_voice_cache()
    yield
    invalidate_voice_cache()


class TestFormLoggable:
    def test_flat_fields_without_files(self):
        out = form_loggable({"model": "m1", "stream": True}, [])
        assert out == {"model": "m1", "stream": True}

    def test_files_meta_attached(self):
        parts = [
            UploadPart(field_name="file", filename="a.wav", content_type="audio/wav", data=b"x" * 100),
            UploadPart(field_name="image[]", filename="b.png", content_type="image/png", data=b"y" * 50),
        ]
        out = form_loggable({"model": "m1"}, parts)
        assert out["model"] == "m1"
        meta = out["__files"]
        assert [m["field"] for m in meta] == ["file", "image[]"]
        assert meta[0]["size"] == 100
        assert meta[0]["filename"] == "a.wav"
        # 原件字节不进落账体
        assert b"x" * 100 not in str(out).encode()


class TestFormRejectParts:
    def test_too_large_flag_drives_413(self):
        assert form_reject_parts(FormReadError("request body too large (max 100 bytes)", too_large=True)) == (
            413,
            "body_too_large",
        )
        assert form_reject_parts(FormReadError("missing boundary")) == (400, "invalid_form")


class TestSpeechVoiceArgument:
    def test_voice_string(self):
        assert speech_voice_argument({"voice": "vivian"}) == "vivian"

    def test_speaker_alias_resolved(self):
        # speaker 是 voice 的别名键名：同样要过归属解析，不能直通上游
        assert speech_voice_argument({"speaker": "t0k1abcdef"}) == "t0k1abcdef"

    def test_dict_form_takes_id(self):
        assert speech_voice_argument({"voice": {"id": "t0k1abcdef"}}) == "t0k1abcdef"

    def test_voice_preferred_over_speaker(self):
        assert speech_voice_argument({"voice": "a", "speaker": "b"}) == "a"

    def test_absent_returns_none(self):
        assert speech_voice_argument({}) is None
        assert speech_voice_argument({"voice": None}) is None

    def test_malformed_value_rejected(self):
        from llmpod.apps.proxyserver.voice import VoiceError

        with pytest.raises(VoiceError):
            speech_voice_argument({"voice": {"id": 123}})
        with pytest.raises(VoiceError):
            speech_voice_argument({"voice": ["t0k1abcdef"]})
        # dict 无 id 属畸形输入：按 VoiceError 拒，不当「未携带」透传畸形值
        with pytest.raises(VoiceError):
            speech_voice_argument({"voice": {"name": "x"}})
        with pytest.raises(VoiceError):
            speech_voice_argument({"voice": {"id": None}})


class TestResolveVoice:
    async def test_display_name_match_is_case_insensitive(self):
        # 注册侧 strip+小写归一落库；解析侧同口径——大小写/空格差异命中同一音色
        db = FakeSession()
        db.preload(_voice_row(id=1, display_name="xiaoming", engine_name="t0k1abcdef"))
        assert (await resolve_voice(db, 1, "XiaoMing")).engine_name == "t0k1abcdef"
        assert (await resolve_voice(db, 1, " xiaoming ")).engine_name == "t0k1abcdef"

    async def test_engine_name_shape_variants_rejected(self):
        """形状守卫认归一化后的值：引擎真名的大小写/空格变体同样拒收。

        引擎对音色名小写归一——泄漏名换个大小写（T0K1ABCDEF）若按原样过
        三级透传出网，引擎侧会归一还原成真名、命中他人 Key 的音色。守卫必须
        在 strip+lower 之后判。
        """
        from llmpod.apps.proxyserver.voice import VoiceError

        db = FakeSession()
        db.preload(_voice_row(id=1, display_name="xiaoming", engine_name="t0k1abcdef"))
        for probe in ("t0k1abcdef", "T0K1ABCDEF", "T0k1aBcDeF", " t0k1abcdef ", "\tt0k1abcdef\n"):
            with pytest.raises(VoiceError):
                await resolve_voice(db, 1, probe)


class TestVoiceCache:
    """解析读侧的进程内存缓存：命中不回源、写后失效即下一请求生效。"""

    async def test_key_names_cached_until_invalidated(self):
        db = FakeSession()
        db.preload(_voice_row(id=1, display_name="xiaoming", engine_name="t0k1abcdef"))
        assert (await resolve_voice(db, 1, "xiaoming")).engine_name == "t0k1abcdef"
        # 换一套数据但不失效：仍是缓存值（证明读侧没回源）
        db2 = FakeSession()
        db2.preload(_voice_row(id=2, display_name="xiaoming", engine_name="t0k1zzzzzz"))
        assert (await resolve_voice(db2, 1, "xiaoming")).engine_name == "t0k1abcdef"
        # 写侧失效（注册/删除同款入口）：下一请求即读到新数据
        invalidate_voice_cache(1)
        assert (await resolve_voice(db2, 1, "xiaoming")).engine_name == "t0k1zzzzzz"

    async def test_platform_id_positive_cached_and_invalidated(self):
        db = FakeSession()
        db.preload(_voice_row(id=3, display_name="v3", engine_name="t0k3abcdef", api_key_id=3))
        assert (await resolve_voice(db, 3, "voice_000000000003")).engine_name == "t0k3abcdef"
        # 命中后换库（行没了）但缓存仍在：归属判定走缓存
        db2 = FakeSession()
        assert (await resolve_voice(db2, 3, "voice_000000000003")).engine_name == "t0k3abcdef"
        # 删除路径的失效口径：Key 名表 + 平台 id 表一起清
        invalidate_voice_cache(3, platform_id="voice_000000000003")
        with pytest.raises(VoiceError):
            await resolve_voice(db2, 3, "voice_000000000003")

    async def test_platform_id_probe_not_cached(self):
        """随机 platform_id 探测不落缓存（负结果不入表，防无界增长）。"""
        from llmpod.apps.proxyserver import voice as voice_mod

        db = FakeSession()
        with pytest.raises(VoiceError):
            await resolve_voice(db, 1, "voice_ffffffffffff")
        assert "voice_ffffffffffff" not in voice_mod._platform_id_cache
        assert voice_mod._platform_id_cache == {}  # 正结果也一条没有


def _voice_row(id: int, display_name: str, engine_name: str, api_key_id: int = 1):
    from datetime import datetime, timezone

    from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

    now = datetime(2024, 1, 2, tzinfo=timezone.utc)
    return VoiceMapping(
        id=id,
        platform_id=f"voice_{id:012d}",
        display_name=display_name,
        api_key_id=api_key_id,
        engine_name=engine_name,
        deployment_id="dep-1",
        endpoint_id=10,
        created_at=now,
        updated_at=now,
    )


def _target(endpoint_id, priority, operations, engine_type="vllm", protocol="openai"):
    return SimpleNamespace(
        endpoint_id=endpoint_id, priority=priority, operations=operations, protocol=protocol, engine_type=engine_type
    )


class TestSpeechCapableTarget:
    def test_highest_priority_endpoint_wins(self):
        # 与 selector 分组口径一致：priority 大者优先（取 min 会定向到低组端点）；
        # 候选只按协议族过滤，operations 不筛掉同族端点。
        from llmpod.apps.proxyserver.voices_api import _speech_capable_target

        entry = SimpleNamespace(
            targets=[
                _target(10, 0, [OPENAI_AUDIO_SPEECH]),
                _target(11, 5, [OPENAI_AUDIO_SPEECH]),
                _target(12, 5, [OPENAI_CHAT]),
                _target(13, 9, [OPENAI_CHAT]),
            ]
        )
        assert _speech_capable_target(entry).endpoint_id == 13

    def test_no_speech_candidate_returns_none(self):
        from llmpod.apps.proxyserver.voices_api import _speech_capable_target

        entry = SimpleNamespace(targets=[_target(13, 9, [OPENAI_CHAT], protocol="anthropic")])
        assert _speech_capable_target(entry) is None

    def test_external_target_without_operations(self):
        from llmpod.apps.proxyserver.voices_api import _speech_capable_target

        entry = SimpleNamespace(targets=[_target(13, 9, [], engine_type="external")])
        assert _speech_capable_target(entry).endpoint_id == 13


class TestImageRequestCount:
    def test_int_form(self):
        assert image_request_count({"n": 3}) == 3

    def test_string_form_from_multipart(self):
        # multipart 字段恒 str：数字串按真张数计费，不能退回 1
        assert image_request_count({"n": "2"}) == 2

    def test_defaults(self):
        assert image_request_count({}) == 1
        assert image_request_count({"n": 0}) == 1
        assert image_request_count({"n": "abc"}) == 1
        assert image_request_count({"n": "-3"}) == 1
        assert image_request_count({"n": True}) == 1  # bool 不是张数


class TestVoiceNames:
    def test_platform_id_shape(self):
        pid = generate_platform_id()
        assert pid.startswith("voice_") and len(pid) == len("voice_") + 12
        assert re.fullmatch(r"voice_[0-9a-f]{12}", pid)

    def test_engine_name_shape(self):
        name = generate_engine_name(tenant_id=3, api_key_id=17)
        assert re.fullmatch(r"t3k17[a-z0-9]{6}", name)
        # 平台直发 Key（tenant None）→ 租户段 0 占位
        assert re.fullmatch(r"t0k17[a-z0-9]{6}", generate_engine_name(None, 17))

    def test_engine_name_guard(self):
        """形似引擎真名形状的入参一律命中守卫。"""
        assert looks_like_engine_name("t0k17abcdef")
        assert looks_like_engine_name("t12k999zzz")
        # 非该形状：放行（预置音色 / 平台 id / 普通名）
        assert not looks_like_engine_name("vivian")
        assert not looks_like_engine_name("voice_aaa111")
        assert not looks_like_engine_name("t1")  # 缺 k 段
        assert not looks_like_engine_name("txk1abc")  # 租户段非数字

    def test_consent_placeholder(self):
        value = consent_placeholder(tenant_id=5, user_id=7)
        assert re.fullmatch(r"llmpod:t5:u7:\d{10}", value)
        # None → 0 占位（平台直发 Key / 数据面无用户概念）
        assert re.fullmatch(r"llmpod:t0:u0:\d{10}", consent_placeholder(None, None))


class TestReadMultipartFields:
    """read_multipart 的重复字段口径：[] 后缀聚合、标量后值覆盖。"""

    @staticmethod
    def _request(parts: list[tuple[str, str]]) -> "object":
        from starlette.requests import Request

        boundary = "testbound"
        chunks = []
        for name, value in parts:
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        chunks.append(f"--{boundary}--\r\n".encode())
        body = b"".join(chunks)
        scope = {
            "type": "http",
            "method": "POST",
            "headers": [(b"content-type", f"multipart/form-data; boundary={boundary}".encode())],
            "query_string": b"",
        }

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        return Request(scope, receive)

    async def test_array_suffix_fields_aggregate(self):
        from llmpod.apps.proxyserver.multipart_in import read_multipart

        req = self._request(
            [
                ("model", "m1"),
                ("timestamp_granularities[]", "word"),
                ("timestamp_granularities[]", "segment"),
            ]
        )
        fields, files = await read_multipart(req, cap=1024)
        assert fields["model"] == "m1"
        assert fields["timestamp_granularities[]"] == ["word", "segment"]
        assert files == []

    async def test_scalar_duplicate_last_value_wins(self):
        """标量字段重复：后值覆盖，不聚合成 list（网关按 str 消费 model/name 等，
        聚合会在路由解析与 .strip() 路径打穿成 500）。"""
        from llmpod.apps.proxyserver.multipart_in import read_multipart

        req = self._request([("model", "m1"), ("model", "nope"), ("stream", "true"), ("stream", "false")])
        fields, files = await read_multipart(req, cap=1024)
        assert fields["model"] == "nope"
        # stream 后值 false：归一后是 bool False（不被前面的 true 污染）
        assert fields["stream"] is False
        assert files == []


class TestAudioDuration:
    """WAV/FLAC 头部精确时长（未压缩格式按 16KB/s 字节折秒会高估 2–6 倍）。"""

    @staticmethod
    def _wav(byte_rate: int, data_size: int, actual_bytes: int | None = None) -> bytes:
        import struct

        actual = data_size if actual_bytes is None else actual_bytes
        wav = b"RIFF" + struct.pack("<I", 36 + actual) + b"WAVE"
        wav += b"fmt " + struct.pack("<I", 16) + struct.pack("<HHIIHH", 1, 1, 16000, byte_rate, 2, 16)
        wav += b"data" + struct.pack("<I", data_size) + b"\x00" * actual
        return wav

    @staticmethod
    def _flac(sample_rate: int, total_samples: int) -> bytes:
        body = bytearray(34)
        packed = (sample_rate << 44) | (1 << 41) | (15 << 36) | total_samples
        body[10:18] = packed.to_bytes(8, "big")
        return b"fLaC" + bytes([0x80]) + len(body).to_bytes(3, "big") + bytes(body) + b"\x00" * 64

    def test_wav_exact_duration(self):
        from llmpod.apps.proxyserver.multipart_in import _audio_duration_seconds

        # 16kHz mono 16bit（byte_rate 32000）、3200 字节 data → 0.1 秒
        assert _audio_duration_seconds(self._wav(32000, 3200)) == 0.1
        # 44.1kHz stereo 16bit（byte_rate 176400）、1 秒数据
        assert _audio_duration_seconds(self._wav(176400, 176400)) == 1.0

    def test_wav_truncated_data_uses_actual_bytes(self):
        from llmpod.apps.proxyserver.multipart_in import _audio_duration_seconds

        # 声明 3200 字节实到 1600：按实际 1600/32000 = 0.05 秒（不多计）
        assert _audio_duration_seconds(self._wav(32000, 3200, actual_bytes=1600)) == 0.05

    def test_flac_streaminfo_duration(self):
        from llmpod.apps.proxyserver.multipart_in import _audio_duration_seconds

        assert _audio_duration_seconds(self._flac(16000, 32000)) == 2.0
        # 流式编码器不写总采样数（实测报告场景）→ None 回落字节折算
        assert _audio_duration_seconds(self._flac(16000, 0)) is None

    def test_non_audio_and_corrupt_return_none(self):
        from llmpod.apps.proxyserver.multipart_in import _audio_duration_seconds

        assert _audio_duration_seconds(b"\x89PNG" + b"\x00" * 64) is None
        assert _audio_duration_seconds(b"RIFF") is None  # 截断头
        assert _audio_duration_seconds(b"fLaC") is None

    def test_form_loggable_attaches_seconds_meta(self):
        from llmpod.apps.proxyserver.multipart_in import form_loggable

        part = UploadPart(field_name="file", filename="a.wav", content_type="audio/wav", data=self._wav(32000, 3200))
        out = form_loggable({"model": "m"}, [part])
        assert out["__files"][0]["seconds"] == 0.1
        # 未知格式不带 seconds（回落字节折算的信号）
        raw = UploadPart(field_name="file", filename="a.mp3", content_type="audio/mpeg", data=b"\xff" * 16000)
        out2 = form_loggable({"model": "m"}, [raw])
        assert "seconds" not in out2["__files"][0]
        assert out2["__files"][0]["size"] == 16000
