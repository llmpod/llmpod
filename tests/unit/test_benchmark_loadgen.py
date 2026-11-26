"""基准测试负载构造：长度达标 / 确定性 / 各请求互不相同。"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.benchmark.loadgen import (
    LOADGEN_VERSION,
    TOKEN_ESTIMATE_NOTE,
    LoadGenerator,
    estimate_text_tokens,
)


class TestPromptLength:
    """构造出的文本估算 token 数恰好等于目标。"""

    @pytest.mark.parametrize("target", [1, 7, 512, 1000, 10_000, 128_000])
    def test_length_hits_target(self, target):
        prompt = LoadGenerator(seed=1, input_tokens=target).prompt(0)
        assert estimate_text_tokens(prompt) == target

    def test_length_is_not_overestimated(self):
        """逐词估算相加会把 10000 token 高估成约 16000 token——这里必须恰好。"""
        generator = LoadGenerator(seed=3, input_tokens=10_000)
        prompt = generator.prompt(5)
        assert len(prompt) < 4 * 10_000 + 64
        assert estimate_text_tokens(prompt) == 10_000

    @pytest.mark.parametrize("index", [0, 1, 2, 999, 123_456])
    def test_every_index_hits_target(self, index):
        """表头随序号变长（位数不同），但每个序号的长度都要达标。"""
        generator = LoadGenerator(seed=9, input_tokens=2048)
        assert estimate_text_tokens(generator.prompt(index)) == 2048

    def test_all_ascii(self):
        """长度能精确命中依赖「全是 ASCII」这个前提。"""
        generator = LoadGenerator(seed=5, input_tokens=4096)
        assert generator.prompt(77).isascii()


class TestDeterminism:
    def test_same_seed_and_index_same_prompt(self):
        first = LoadGenerator(seed=42, input_tokens=1000).prompt(3)
        second = LoadGenerator(seed=42, input_tokens=1000).prompt(3)
        assert first == second

    def test_different_seed_different_prompt(self):
        first = LoadGenerator(seed=1, input_tokens=1000).prompt(0)
        second = LoadGenerator(seed=2, input_tokens=1000).prompt(0)
        assert first != second

    def test_filling_words_differ_by_seed(self):
        """表头之后的填充内容也随种子变，不只是表头里的那个数字。"""
        first = LoadGenerator(seed=1, input_tokens=1000).prompt(0).rsplit(" ", 1)[-1]
        second = LoadGenerator(seed=2, input_tokens=1000).prompt(0).rsplit(" ", 1)[-1]
        assert first != second


class TestUniqueness:
    def test_requests_differ_from_each_other(self):
        """各请求内容互不相同，网关会话亲和的首边界才不会撞。"""
        generator = LoadGenerator(seed=8, input_tokens=300)
        prompts = {generator.prompt(i) for i in range(5000)}
        assert len(prompts) == 5000

    def test_large_indices_do_not_collide(self):
        generator = LoadGenerator(seed=8, input_tokens=64)
        # 序号 1 与 10 表头不同；即便只看表头之后的内容，也不能撞
        assert generator.prompt(1) != generator.prompt(10) != generator.prompt(100) != generator.prompt(1000)

    def test_vocabulary_has_distinct_words(self):
        """填充部分用的是 512 词的固定词表：去重后不超过 512，且大部分都被用到。"""
        prompt = LoadGenerator(seed=6, input_tokens=50_000).prompt(0)
        header_words = set(LoadGenerator(seed=6, input_tokens=16).prompt(0).split(" "))
        filling = {word for word in prompt.split(" ") if word and word not in header_words}
        assert len(filling) <= 512
        assert len(filling) > 200

    @pytest.mark.parametrize("target", [1, 2, 3, 4, 5])
    def test_tiny_targets_still_differ_between_requests(self, target):
        """目标只有几个 token 时，裁切不能把区分请求的序号裁掉。

        序号放在最前面且后面紧跟空格，所以任何长度下两个不同序号的文本必然不同。
        """
        generator = LoadGenerator(seed=11, input_tokens=target)
        prompts = {generator.prompt(i) for i in range(2000)}
        assert len(prompts) == 2000

    def test_prefix_indices_are_never_confused(self):
        """一个序号是另一个的前缀时（12 与 123），裁切后也不能变成同一段。"""
        generator = LoadGenerator(seed=11, input_tokens=1)
        assert generator.prompt(1) != generator.prompt(10) != generator.prompt(100) != generator.prompt(1000)


class TestMessages:
    def test_single_user_message(self):
        generator = LoadGenerator(seed=1, input_tokens=100)
        assert generator.messages(4) == [{"role": "user", "content": generator.prompt(4)}]

    def test_token_estimate_is_stable(self):
        generator = LoadGenerator(seed=1, input_tokens=100)
        assert generator.token_estimate() == 100


def test_version_and_note_are_exposed():
    assert LOADGEN_VERSION == "g1"
    assert "估算" in TOKEN_ESTIMATE_NOTE
