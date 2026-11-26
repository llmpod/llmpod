"""基准测试负载构造：长度达标 / 确定性 / 各请求互不相同 / 自然语言形态 / 词表自检。"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.benchmark import loadgen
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

    def test_long_prompt_uses_most_of_the_vocabulary(self):
        """5 万 token 的长文本会把词表几乎用遍——请求之间内容不会高度重复。"""
        vocabulary = {w for words in loadgen._VOCABULARY.values() for w in words.split()}
        used = set(_filling_words(LoadGenerator(seed=6, input_tokens=50_000).prompt(0)))
        assert used <= vocabulary
        assert len(used) > len(vocabulary) * 0.8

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
    """版本号随生成方式递增：g2 起负载是自然形态的英文词（g1 是随机字母串，实际长度是标称的近 2 倍）。"""
    assert LOADGEN_VERSION == "g2"
    assert "估算" in TOKEN_ESTIMATE_NOTE
    assert "实测以响应 usage 为准" in TOKEN_ESTIMATE_NOTE


def _filling_words(prompt: str) -> list[str]:
    """取出负载里的填充词：去掉开头的表头与可能被截去尾部的末词。

    表头是固定的一句（``N request of the benchmark run.``，7 个词）。
    """
    return prompt.split(" ")[7:-1]


class TestNaturalLanguageLoad:
    """负载是自然形态的英文——「4 字符 ≈ 1 token」的估算口径只对自然语言成立。"""

    def _vocabulary(self) -> set[str]:
        return {w for words in loadgen._VOCABULARY.values() for w in words.split()}

    def test_load_is_english_words_from_the_vocabulary(self):
        vocabulary = self._vocabulary()
        for index in (0, 3, 77, 1234):
            words = _filling_words(LoadGenerator(seed=5, input_tokens=2000).prompt(index))
            unknown = set(words) - vocabulary
            assert not unknown, f"序号 {index} 的负载里有词表之外的词: {sorted(unknown)[:6]}"

    def test_no_random_letter_strings(self):
        """对比 g1：负载里不再有随机字母串——那种文本真实长度是标称的近 2 倍。"""
        words = _filling_words(LoadGenerator(seed=5, input_tokens=4000).prompt(0))
        assert len(words) > 500
        # 全是 2–7 个字母的常用英文词
        assert all(2 <= len(w) <= 7 and w.isalpha() for w in words)

    def test_length_mix_keeps_average_word_length_near_three(self):
        """平均词长约 3 个字母 → 连同空格约 4 字符 1 token，与估算口径一致。

        常用英文词在分词器里几乎都是整词一个 token，所以平均词长直接决定估算准不准。
        真机实测（Qwen3 分词器）：这个配比下真实/标称 ≈ 0.94–0.98。
        """
        generator = LoadGenerator(seed=11, input_tokens=20_000)
        words = _filling_words(generator.prompt(0))
        average = sum(len(w) for w in words) / len(words)
        assert 2.8 <= average <= 3.3, f"平均词长 {average:.2f}"

    def test_vocabulary_buckets_match_weights(self):
        """每档词表都有权重、每档权重都有词表——取词函数依赖这个一一对应。"""
        assert set(loadgen._VOCABULARY) == set(loadgen._LENGTH_WEIGHTS)
        assert all(w > 0 for w in loadgen._LENGTH_WEIGHTS.values())

    def test_every_word_matches_its_bucket_length(self):
        for n, words in loadgen._VOCABULARY.items():
            for word in words.split():
                assert len(word) == n, f"{n} 字母档里有 {word!r}"
                assert word.isalpha() and word.isascii()

    def test_bucket_weight_decides_how_often_a_length_is_drawn(self):
        """某档被取到的频率只取决于它的权重，不取决于它有多少词。"""
        picker = loadgen._build_picker(seed=1)
        import random

        rng = random.Random(0)
        draws = [len(picker(rng)) for _ in range(20_000)]
        total = sum(loadgen._LENGTH_WEIGHTS.values())
        for n, weight in loadgen._LENGTH_WEIGHTS.items():
            share = draws.count(n) / len(draws)
            expected = weight / total
            assert abs(share - expected) < 0.02, f"{n} 字母档占比 {share:.3f}，期望 {expected:.3f}"


class TestVocabularySelfCheck:
    """启动期自检：词表是手写字面量，最容易出的错必须在这里拦住。"""

    def test_passes_on_the_real_vocabulary(self):
        loadgen._check_vocabulary()

    def test_bucket_without_weight_is_caught(self, monkeypatch):
        """加了档忘配权重：拦。"""
        weights = dict(loadgen._LENGTH_WEIGHTS)
        del weights[7]
        monkeypatch.setattr(loadgen, "_LENGTH_WEIGHTS", weights)
        with pytest.raises(RuntimeError, match=("档位 .* 不一致")):
            loadgen._check_vocabulary()

    def test_word_in_wrong_bucket_is_caught(self, monkeypatch):
        """词长与所在档不符（典型原因：忘了按空格拆开，整串成了一个「词」）：拦。"""
        broken = dict(loadgen._VOCABULARY)
        broken[3] = broken[3] + " toolong"
        monkeypatch.setattr(loadgen, "_VOCABULARY", broken)
        with pytest.raises(RuntimeError, match="长度或字符不符"):
            loadgen._check_vocabulary()

    def test_duplicate_word_is_caught(self, monkeypatch):
        broken = dict(loadgen._VOCABULARY)
        broken[4] = broken[4] + " able"
        monkeypatch.setattr(loadgen, "_VOCABULARY", broken)
        with pytest.raises(RuntimeError, match="重复"):
            loadgen._check_vocabulary()

    def test_non_word_fragment_is_caught(self, monkeypatch):
        """词表是手写字面量，混进带标点或数字的片段（如从别处粘贴时带上的）：拦。"""
        monkeypatch.setattr(loadgen, "_VOCABULARY", {3: "the and for was not you 12ab"})
        monkeypatch.setattr(loadgen, "_LENGTH_WEIGHTS", {3: 1})
        with pytest.raises(RuntimeError, match="长度或字符不符"):
            loadgen._check_vocabulary()

    def test_empty_bucket_is_caught(self, monkeypatch):
        monkeypatch.setattr(loadgen, "_VOCABULARY", {3: "the and for", 4: "   "})
        monkeypatch.setattr(loadgen, "_LENGTH_WEIGHTS", {3: 1, 4: 1})
        with pytest.raises(RuntimeError, match="4 字母档是空的"):
            loadgen._check_vocabulary()
