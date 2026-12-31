"""pricing 纯函数测试（compute_cost / estimate_cost）。"""

from __future__ import annotations

from decimal import Decimal

from llmpod.apps.proxyserver.pricing import (
    compute_cost,
    estimate_cost,
    estimate_prompt_tokens,
    estimate_text_tokens,
    image_request_count,
    metering_columns,
    stt_settle_seconds,
)
from llmpod.apps.proxyserver.snapshot import RouteEntry
from llmpod.config.operations import (
    OPENAI_AUDIO_SPEECH,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_RESPONSES,
    OPENAI_RERANK,
)


def _entry(**kw) -> RouteEntry:
    base = dict(
        route_id=1,
        name="m",
        status="published",
        input_price_per_mtok=Decimal("2"),
        output_price_per_mtok=Decimal("4"),
    )
    base.update(kw)
    return RouteEntry(**base)


class TestComputeCost:
    def test_anthropic_cache_components_are_part_of_prompt(self):
        entry = _entry(
            input_price_per_mtok=Decimal("2"),
            output_price_per_mtok=Decimal("4"),
            cached_input_price_per_mtok=Decimal("0.5"),
        )
        usage = {
            "input_tokens": 50,
            "cache_creation_input_tokens": 1000,
            "cache_read_input_tokens": 200,
            "output_tokens": 10,
        }
        # 缓存写入按既有输入价；缓存读取按路由配置的缓存价。
        assert compute_cost(entry, "anthropic.messages", usage) == Decimal("0.00224")

    def test_chat_input_output(self):
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("4"))
        usage = {"prompt_tokens": 1000, "completion_tokens": 500}
        assert compute_cost(entry, OPENAI_CHAT, usage) == Decimal("0.004")

    def test_responses_output_includes_reasoning(self):
        """responses 计费：output_tokens 已含推理 token，整量按输出价（无推理加价档）。"""
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("4"))
        usage = {
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "output_tokens_details": {"reasoning_tokens": 300},
        }
        assert compute_cost(entry, OPENAI_RESPONSES, usage) == Decimal("0.004")

    def test_responses_cached_input_not_double_counted(self):
        """responses 的 input_tokens 已含 cached：cached 只换档价、不从 prompt 里再扣。"""
        entry = _entry(
            input_price_per_mtok=Decimal("2"),
            output_price_per_mtok=Decimal("0"),
            cached_input_price_per_mtok=Decimal("0.5"),
        )
        usage = {
            "prompt_tokens": 1000,  # 含 cached 400（responses 口径）
            "input_tokens_details": {"cached_tokens": 400},
            "completion_tokens": 0,
        }
        # uncached=600 → 600/1e6*2=0.0012；cached=400 → 400/1e6*0.5=0.0002；合计 0.0014
        assert compute_cost(entry, OPENAI_RESPONSES, usage) == Decimal("0.0014")

    def test_chat_cached_differentiated(self):
        entry = _entry(
            input_price_per_mtok=Decimal("2"),
            cached_input_price_per_mtok=Decimal("0.5"),
        )
        usage = {
            "prompt_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 400},
            "completion_tokens": 0,
        }
        # uncached=600 → 600/1e6*2=0.0012；cached=400 → 400/1e6*0.5=0.0002；合计 0.0014
        assert compute_cost(entry, OPENAI_CHAT, usage) == Decimal("0.0014")

    def test_embeddings(self):
        """embeddings 复用 input 价（单模型定价：输入 token 单价唯一）。"""
        entry = _entry(input_price_per_mtok=Decimal("1.5"))
        usage = {"prompt_tokens": 1000}
        assert compute_cost(entry, OPENAI_EMBEDDINGS, usage) == Decimal("0.0015")

    def test_rerank(self):
        """rerank 同 embeddings：全量 token 按 input 价。"""
        entry = _entry(input_price_per_mtok=Decimal("1"))
        usage = {"prompt_tokens": 2000}
        assert compute_cost(entry, OPENAI_RERANK, usage) == Decimal("0.002")

    def test_no_price_returns_none(self):
        entry = _entry(input_price_per_mtok=None, output_price_per_mtok=None)
        usage = {"prompt_tokens": 1000}
        assert compute_cost(entry, OPENAI_EMBEDDINGS, usage) is None

    def test_empty_usage_returns_none(self):
        entry = _entry()
        assert compute_cost(entry, OPENAI_CHAT, None) is None

    def test_chat_no_prices_returns_none(self):
        entry = _entry(
            input_price_per_mtok=None,
            output_price_per_mtok=None,
            cached_input_price_per_mtok=None,
        )
        usage = {"prompt_tokens": 1000, "completion_tokens": 500}
        assert compute_cost(entry, OPENAI_CHAT, usage) is None

    def test_stt_seconds_cost(self):
        """转写按秒：usage.seconds × 元/秒；无价格或无秒数 → None。"""
        entry = _entry(stt_price_per_second=Decimal("0.01"))
        assert compute_cost(entry, OPENAI_AUDIO_TRANSCRIPTIONS, {"seconds": 12.5}) == Decimal("0.125")
        entry_free = _entry()
        assert compute_cost(entry_free, OPENAI_AUDIO_TRANSCRIPTIONS, {"seconds": 12.5}) is None
        assert compute_cost(entry, OPENAI_AUDIO_TRANSCRIPTIONS, {}) is None
        assert compute_cost(entry, OPENAI_AUDIO_TRANSCRIPTIONS, None) is None

    def test_speech_token_cost_reuses_mtok(self):
        """TTS 走 token 双段（per_mtok 两列复用；audio_speech 属生成式档）。"""
        entry = _entry()
        usage = {"prompt_tokens": 1_000_000, "completion_tokens": 500_000}
        assert compute_cost(entry, OPENAI_AUDIO_SPEECH, usage) == Decimal("4")  # 1×2 + 0.5×4

    def test_images_cost_by_request_side(self):
        """文生图：张数 × 尺寸命中档单价（最小可容纳有界档；无上界末档兜超界）。"""
        tiers = [
            {"until_edge": 512, "price": "0.02"},
            {"until_edge": 1024, "price": "0.05"},
            {"price": "0.1"},  # 无上界末档
        ]
        entry = _entry(image_tiers=tiers)
        # 512x300 → 最长边 512，命中 ≤512 档
        assert compute_cost(entry, OPENAI_IMAGES_GENERATIONS, {"images": 1, "image_size": "512x300"}) == Decimal("0.02")
        # 768x1024 → 最长边 1024，命中 ≤1024 档（不是更小的 512 档）
        assert compute_cost(entry, OPENAI_IMAGES_GENERATIONS, {"images": 2, "image_size": "768x1024"}) == Decimal("0.1")
        # 2048x2048 超全部有界档 → 无上界末档
        assert compute_cost(entry, OPENAI_IMAGES_GENERATIONS, {"images": 1, "image_size": "2048x2048"}) == Decimal(
            "0.1"
        )
        # n 缺省按 1；size 缺省按官方缺省 1024 所在档
        assert compute_cost(entry, OPENAI_IMAGES_GENERATIONS, {"images": 1, "image_size": ""}) == Decimal("0.05")
        # 无档表 → 不计费
        assert compute_cost(_entry(), OPENAI_IMAGES_GENERATIONS, {"images": 1, "image_size": "1024x1024"}) is None
        # 档表没有无上界末档且超界 → 不计费（配置责任）
        bounded_only = _entry(image_tiers=[{"until_edge": 1024, "price": "0.05"}])
        assert compute_cost(bounded_only, OPENAI_IMAGES_GENERATIONS, {"images": 1, "image_size": "2048x2048"}) is None


class TestEstimateCost:
    def test_cjk_prompt_estimate(self):
        # 1000 汉字：len//4=250 是错的，应按非 ASCII ×1 ≈ 1000
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("4"))
        payload = {"messages": [{"role": "user", "content": "汉" * 1000}]}
        est = estimate_cost(entry, OPENAI_CHAT, payload)
        expected = Decimal("1000") / 1_000_000 * Decimal("2") + Decimal("4096") / 1_000_000 * Decimal("4")
        assert est == expected

    def test_anthropic_block_system_estimate(self):
        """anthropic 官方 system 允许内容块数组形态——不应 TypeError。"""
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("0"))
        payload = {
            "system": [{"type": "text", "text": "you are helpful"}],  # 15 ascii → 4
            "messages": [{"role": "user", "content": "hi"}],  # 2 ascii → 1
        }
        assert estimate_cost(entry, "anthropic.messages", payload) == Decimal("5") / 1_000_000 * Decimal("2")

    def test_anthropic_string_system_estimate(self):
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("0"))
        payload = {"system": "you are helpful", "messages": [{"role": "user", "content": "hi"}]}
        assert estimate_cost(entry, "anthropic.messages", payload) == Decimal("5") / 1_000_000 * Decimal("2")

    def test_anthropic_tool_result_content_blocks(self):
        def estimate(content):
            result = {"type": "tool_result", "tool_use_id": "t1", "content": content}
            payload = {"messages": [{"role": "user", "content": [result]}]}
            return estimate_prompt_tokens(payload, "anthropic.messages")

        blocks = [
            {"type": "text", "text": "结果"},
            {"type": "image", "source": {"type": "base64", "data": "AAAA"}},
            {"type": "text", "text": "abcd"},
        ]
        assert estimate(blocks) == estimate("结果abcd") == 3
        assert estimate([]) == 0

    def test_estimate_prompt_tokens_shared(self):
        """estimate_prompt_tokens 供配额 precheck 复用（与预扣同口径）。"""
        assert estimate_prompt_tokens({"messages": [{"role": "u", "content": "汉" * 100}]}, OPENAI_CHAT) == 100

    def test_text_estimates_match_per_codepoint_count(self):
        """预扣与流式断连估算都按 Python 码点计数，ASCII 合计后向上取整。"""
        for text in (
            "",
            "abcd",
            "abcde",
            "ab中cd文e",
            "\x7f\x80",
            "abc\x7f\x80",
            "e\u0301😀",
            "\ud800中\udc00",
            "\ud83d\ude00",
        ):
            ascii_chars = sum(ord(ch) < 128 for ch in text)
            expected = (ascii_chars + 3) // 4 + len(text) - ascii_chars
            assert estimate_text_tokens(text) == expected
            payload = {"messages": [{"role": "user", "content": text}]}
            assert estimate_prompt_tokens(payload, OPENAI_CHAT) == expected

    def test_non_string_input_and_prompt_counted_as_empty(self):
        """speech 的 input / 图与转写的 prompt 非字符串（truthy 的 int/list/dict）：
        按空计，不进 isascii 炸 500（同族 _content_to_text 的收口口径）。"""
        assert estimate_prompt_tokens({"input": 123, "model": "m"}, OPENAI_AUDIO_SPEECH) == 0
        assert estimate_prompt_tokens({"input": ["hi"], "model": "m"}, OPENAI_AUDIO_SPEECH) == 0
        assert estimate_prompt_tokens({"input": {"a": 1}, "model": "m"}, OPENAI_AUDIO_SPEECH) == 0
        assert estimate_prompt_tokens({"prompt": ["a cat"], "model": "m"}, OPENAI_IMAGES_GENERATIONS) == 0

    def test_ascii_prompt_estimate(self):
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("0"))
        payload = {"messages": [{"role": "user", "content": "hello world"}]}  # 11 ascii 字符
        # est_prompt = ceil(11/4) = 3，completion 价 0 → 仅输入
        assert estimate_cost(entry, OPENAI_CHAT, payload) == Decimal("3") / 1_000_000 * Decimal("2")

    def test_max_tokens_output_estimate(self):
        entry = _entry(input_price_per_mtok=Decimal("0"), output_price_per_mtok=Decimal("4"))
        payload = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
        # est_completion = max_tokens = 100
        assert estimate_cost(entry, OPENAI_CHAT, payload) == Decimal("100") / 1_000_000 * Decimal("4")

    def test_responses_max_output_tokens_estimate(self):
        """responses 预扣：max_output_tokens 封顶输出估算，instructions+input 进输入估算。"""
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("4"))
        payload = {
            "instructions": "be brief",  # 8 ascii
            "input": [
                {"type": "message", "role": "user", "content": "hi"},  # 2 ascii
                {"type": "function_call", "call_id": "c", "name": "f", "arguments": "{}"},  # 2 ascii
                {"type": "function_call_output", "call_id": "c", "output": "done"},  # 4 ascii
            ],
            "max_output_tokens": 100,
        }
        # 拼接后 16 ascii → ceil(16/4)=4
        expected = Decimal("4") / 1_000_000 * Decimal("2") + Decimal("100") / 1_000_000 * Decimal("4")
        assert estimate_cost(entry, OPENAI_RESPONSES, payload) == expected

    def test_responses_string_input_estimate(self):
        entry = _entry(input_price_per_mtok=Decimal("2"), output_price_per_mtok=Decimal("0"))
        payload = {"input": "汉" * 100}
        assert estimate_cost(entry, OPENAI_RESPONSES, payload) == Decimal("100") / 1_000_000 * Decimal("2")

    def test_embeddings_estimate(self):
        """embeddings 预扣估算同样走 input 价。"""
        entry = _entry(input_price_per_mtok=Decimal("1.5"), output_price_per_mtok=None)
        payload = {"input": "汉" * 500}
        assert estimate_cost(entry, OPENAI_EMBEDDINGS, payload) == Decimal("500") / 1_000_000 * Decimal("1.5")

    def test_rerank_estimate(self):
        entry = _entry(input_price_per_mtok=Decimal("1"), output_price_per_mtok=None)
        payload = {"query": "汉" * 100, "documents": ["汉" * 400]}
        assert estimate_cost(entry, OPENAI_RERANK, payload) == Decimal("500") / 1_000_000 * Decimal("1")


class TestMeteringColumns:
    def test_image_size_records_raw_string(self):
        """image_size 落请求原始串：真值原样、缺省（空串）与非字符串记 None。

        对账区分「没传 size（计费按官方缺省 1024x1024 折档）」与「显式传了
        尺寸」靠本列；畸形串原样保留（折档归一是计费侧的事）。
        """
        tiers = [{"until_edge": 1024, "price": "0.05"}]
        entry = _entry(image_tiers=tiers)
        # 显式传尺寸
        _, _, tier, raw = metering_columns(entry, {"images": 2, "image_size": "1024x768"})
        assert (tier, raw) == (1024, "1024x768")
        # 缺省（适配器口径空串）：计费折 1024 档，落账 raw=None
        _, _, tier, raw = metering_columns(entry, {"images": 1, "image_size": ""})
        assert (tier, raw) == (1024, None)
        # 畸形串原样保留，档位按缺省 1024 折
        _, _, tier, raw = metering_columns(entry, {"images": 1, "image_size": "big"})
        assert (tier, raw) == (1024, "big")

    def test_stt_and_non_modal(self):
        """STT 秒数归 Decimal 落账；非多模态 usage 四值全 None。"""
        entry = _entry()
        seconds, images, tier, raw = metering_columns(entry, {"seconds": 12.5})
        assert (seconds, images, tier, raw) == (Decimal("12.5"), None, None, None)
        # 0/负秒不落（与计费同口径：无有效信号记 NULL）
        seconds, *_ = metering_columns(entry, {"seconds": 0})
        assert seconds is None
        assert metering_columns(entry, {"prompt_tokens": 5}) == (None, None, None, None)
        assert metering_columns(entry, None) == (None, None, None, None)

    def test_image_size_clipped_to_column_width(self):
        """超列宽（String(32)）的 size 串按码点截断：落账 fire-and-forget，超宽
        INSERT 被拒会丢整行计量（钱包已扣）——宁可串截断，不可丢计量。"""
        tiers = [{"until_edge": 1024, "price": "0.05"}]
        entry = _entry(image_tiers=tiers)
        oversized = "x" * 40
        *_, raw = metering_columns(entry, {"images": 1, "image_size": oversized})
        assert raw == "x" * 32
        # 列宽内的原样保留
        *_, raw = metering_columns(entry, {"images": 1, "image_size": "1024x768"})
        assert raw == "1024x768"


class TestImageRequestCount:
    def test_integral_float_counts_real_n(self):
        """JSON 整数可落成 float（2.0）：body 原样转发、上游 pydantic 宽松解析按
        int 收并按 n 张生成——预扣与结算须与实际生成量对齐，传 10.0 不能按 1 张计费。
        """
        assert image_request_count({"n": 2.0}) == 2
        assert image_request_count({"n": 10.0}) == 10
        # 非整数 float / 零与负数 / bool / 缺省都按 1（bool 不是 float 子类天然隔离）
        assert image_request_count({"n": 2.5}) == 1
        assert image_request_count({"n": 0.0}) == 1
        assert image_request_count({"n": True}) == 1

    def test_digit_like_chars_fall_back_to_one(self):
        """isdigit 收上标等 int() 拒收的字符（"²".isdigit() 是 True、int("²") 抛
        ValueError——估算在预扣前，500 且 TPM 占位来不及归还），isdecimal 与
        int() 接受集精确一致。"""
        assert image_request_count({"n": "²"}) == 1
        assert image_request_count({"n": "٣"}) == 3  # 阿拉伯-印度数字：isdecimal 与 int() 都收
        assert image_request_count({"n": "3"}) == 3
        assert image_request_count({}) == 1


class TestSttSettleSeconds:
    def test_usage_source_enum_values_pinned(self):
        from llmpod.config.enums import UsageSource

        assert [m.value for m in UsageSource] == ["delivered", "upstream", "estimated", "media", "missing"]

    def test_stt_settle_returns_usage_source_enum(self):
        from llmpod.config.enums import UsageSource

        payload = {"__files": [{"field": "file", "size": 128000, "seconds": 10.0}]}
        seconds, source = stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, None, payload)
        assert (seconds, source) == (10.0, UsageSource.MEDIA) and isinstance(source, UsageSource)
        seconds, source = stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, {"seconds": 5.0}, payload)
        assert (seconds, source) == (5.0, UsageSource.UPSTREAM) and isinstance(source, UsageSource)
        seconds, source = stt_settle_seconds(OPENAI_CHAT, None, payload)
        assert (seconds, source) == (None, UsageSource.MISSING) and isinstance(source, UsageSource)

    def test_fallback_only_without_upstream_signal(self):
        payload = {"__files": [{"field": "file", "size": 128000, "seconds": 10.0}]}
        for usage in (None, {}):
            assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, usage, payload) == (10.0, "media")
        for seconds in (0.0, 5.0):
            usage = {"seconds": seconds}
            assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, usage, payload) == (seconds, "upstream")
        assert stt_settle_seconds(OPENAI_CHAT, None, payload) == (None, "missing")

    def test_only_restore_local_vllm_rounded_duration(self):
        payload = {"__files": [{"field": "file", "seconds": 18.97}]}
        for seconds, expected in [(19, (18.97, "media")), (0, (0, "upstream")), (20, (20, "upstream"))]:
            usage = {"seconds": seconds, "upstream_usage": {"type": "duration", "seconds": seconds}}
            assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, usage, payload, local_vllm=True) == expected
            assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, usage, payload) == (seconds, "upstream")
        usage = {"seconds": 19, "upstream_usage": {"duration": 19}}
        assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, usage, payload, local_vllm=True) == (19, "upstream")

    def test_unknown_duration_only_affects_reservation(self):
        entry = _entry(stt_price_per_second=Decimal("0.01"))
        payload = {"__files": [{"field": "file", "size": 160000}]}
        assert estimate_cost(entry, OPENAI_AUDIO_TRANSCRIPTIONS, payload) == Decimal("0.10")
        assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, None, payload) == (None, "missing")
        assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, {"total_tokens": 12}, payload) == (None, "missing")

    def test_invalid_seconds_do_not_override_file_or_enter_ledger(self):
        entry = _entry(stt_price_per_second=Decimal("0.01"))
        payload = {"__files": [{"field": "file", "size": 4096, "seconds": 1.5}]}
        for bad in (True, -1, "2.5", float("inf"), float("nan"), 10**1000):
            usage = {"seconds": bad}
            assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, usage, payload) == (1.5, "media")
            assert compute_cost(entry, OPENAI_AUDIO_TRANSCRIPTIONS, usage) is None
            assert metering_columns(entry, usage)[0] is None

    def test_message_attachments_do_not_count_as_transcription_time(self):
        payload = {"__files": [{"field": "file", "seconds": 1.5}, {"field": "reference", "seconds": 22}]}
        assert stt_settle_seconds(OPENAI_AUDIO_TRANSCRIPTIONS, None, payload) == (1.5, "media")


class TestTypedInputsNoCrash:
    """rerank query / responses instructions 非字符串（truthy 的 list/dict/int）：
    按空计不进 join 炸 500（外部实测 rerank 对象型 query 打穿成纯文本 500 的回归）。"""

    def test_rerank_non_string_query(self):
        assert estimate_prompt_tokens({"query": ["红色星球"], "documents": ["d"]}, OPENAI_RERANK) == 1
        assert estimate_prompt_tokens({"query": {"a": 1}}, OPENAI_RERANK) == 0
        assert estimate_prompt_tokens({"query": 5, "documents": ["火星"]}, OPENAI_RERANK) == 2  # 2 汉字

    def test_responses_non_string_instructions(self):
        assert estimate_prompt_tokens({"instructions": ["x"], "input": "hi"}, OPENAI_RESPONSES) == 1
        assert estimate_prompt_tokens({"instructions": 5, "input": "hi"}, OPENAI_RESPONSES) == 1
        assert estimate_prompt_tokens({"instructions": {"a": 1}, "input": "汉" * 10}, OPENAI_RESPONSES) == 10


class TestEstimateSttSecondsPrecise:
    """折秒优先取头部精确时长（WAV/FLAC 元信息 seconds）；无该元信息回落字节折算。"""

    def test_precise_seconds_preferred(self):
        from llmpod.apps.proxyserver.pricing import estimate_stt_seconds

        # 同一文件 3200 字节：按字节折是 0.2 秒、头部精确 0.1 秒 → 取 0.1
        assert estimate_stt_seconds({"__files": [{"field": "f", "size": 3200, "seconds": 0.1}]}) == 0.1

    def test_mixed_files_sum_each_own_basis(self):
        from llmpod.apps.proxyserver.pricing import estimate_stt_seconds

        # 一个带精确秒（0.1）、一个只有字节数（16000 → 1.0 秒）：各按各的口径求和
        payload = {"__files": [{"field": "f1", "size": 3200, "seconds": 0.1}, {"field": "f2", "size": 16000}]}
        assert abs(estimate_stt_seconds(payload) - 1.1) < 1e-9

    def test_byte_fallback_without_meta(self):
        from llmpod.apps.proxyserver.pricing import estimate_stt_seconds

        assert estimate_stt_seconds({"__files": [{"field": "f", "size": 16000}]}) == 1.0
        assert estimate_stt_seconds({}) == 0.0
        assert estimate_stt_seconds(None) == 0.0
