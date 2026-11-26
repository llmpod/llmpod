"""基准测试的负载构造：按目标 token 数生成确定性输入文本。

前缀连续与否是模式的**语义**而不是实现细节——它直接决定请求落在路由池的哪个端点
上。网关的会话亲和按「每条非垫场消息」各算一个边界哈希，查时从最长往回取首个命中。
固定并发与阶梯每个请求只有一条 user 消息：只要这条消息的内容互不相同，第一个边界
就永远不命中 → 请求按权重散布到全部端点，测的是路由池整体；同时保证「每请求输入
长度达标」与「前缀缓存未命中」的冷路径语义成立。

token 数没有 tokenizer 依赖，用带来源的估算（与网关计费预估同一口径：ASCII 4 字符
≈ 1 token，其余每字 1 token）。**报告一律以响应 usage 的实测为准**，这里的目标值只是
构造意图。同一 (seed, 序号) 永远生成同一段文本，负载可复现。
"""

from __future__ import annotations

import random

from llmpod.apps.proxyserver.pricing import _text_token_estimate

# 构造器版本：生成方式变了就递增，随 run 的配置快照落库，旧报告据此知道自己用的哪版
LOADGEN_VERSION = "g1"

# token 估算口径说明（写进配置快照与报告）
TOKEN_ESTIMATE_NOTE = (
    "输入长度为估算值：无 tokenizer 依赖，按 ASCII 约 4 字符 1 token、其余字符 1 字 1 token 构造；实测以响应 usage 为准"
)

# 每个词的字符跨度：纯 ASCII 小写字母。真实分词器下英文约 4 字符 1 token，与估算口径吻合
_WORD_MIN = 4
_WORD_MAX = 8
_ALPHABET = "abcdefghijklmnopqrstuvwxyz"
_VOCABULARY_SIZE = 512
_CHARS_PER_TOKEN = 4


def estimate_text_tokens(text: str) -> int:
    """文本的估算 token 数（与网关计费预估同一口径）。"""
    return _text_token_estimate(text)


class LoadGenerator:
    """确定性负载生成器。同一种子下，同序号的请求永远得到同一段输入。"""

    def __init__(self, *, seed: int, input_tokens: int) -> None:
        self.seed = seed
        self.input_tokens = input_tokens
        self._vocabulary = _build_vocabulary(seed)

    def messages(self, index: int) -> list[dict]:
        """第 ``index`` 个请求的 messages：单条 user 消息，内容各请求互不相同。

        只有生成出来的文本全是 ASCII 时，估算 token 数才恰好等于目标值——词汇表与表头
        都保证这一点。
        """
        return [{"role": "user", "content": self.prompt(index)}]

    def prompt(self, index: int) -> str:
        """第 ``index`` 个请求的输入文本。

        序号放在**最前面**：文本按目标长度裁切，序号若夹在句子中间，极短的目标长度
        （如 1 token 只有 4 个字符）会把它裁掉，导致不同请求的内容完全相同。开头不同，
        再长的填充也只是附加在后面。

        长度按**字符数**做预算：逐词估算再相加会把一个 5 字母的词算成 2 token，而它在
        整句里只占约 1.25 token，系统性高估约六成。最后一个词可能被截去尾部，以便整段
        估算恰好等于目标——文本末尾少几个字母对负载没有影响，长度达标才有。
        """
        rng = _rng(self.seed, "prompt", index)
        header = f"{index} request of the benchmark run, generated with seed {self.seed}."
        total_chars = _CHARS_PER_TOKEN * self.input_tokens
        parts: list[str] = [header]
        length = len(header)
        while length < total_chars:
            word = self._vocabulary[rng.randrange(len(self._vocabulary))]
            parts.append(word)
            length += len(word) + 1  # 词前有一个空格
        return " ".join(parts)[:total_chars]

    def token_estimate(self) -> int:
        """全部请求共同的估算 token 数（表头在各序号间只差几位数字，差别在 1 token 内）。"""
        return estimate_text_tokens(self.prompt(0))


def _rng(seed: int, *stream: object) -> random.Random:
    """按种子与流名派生独立随机流：不同的键互不影响，同一个键永远得到同一个流。"""
    joined = "|".join(str(key) for key in stream)
    return random.Random(f"{LOADGEN_VERSION}:{seed}:{joined}")


def _build_vocabulary(seed: int) -> list[str]:
    """由种子生成一份固定词表（512 个互不相同的假词）。"""
    rng = _rng(seed, "vocabulary")
    vocabulary: list[str] = []
    seen: set[str] = set()
    while len(vocabulary) < _VOCABULARY_SIZE:
        length = rng.randint(_WORD_MIN, _WORD_MAX)
        word = "".join(rng.choice(_ALPHABET) for _ in range(length))
        if word not in seen:
            seen.add(word)
            vocabulary.append(word)
    return vocabulary


__all__ = [
    "LOADGEN_VERSION",
    "TOKEN_ESTIMATE_NOTE",
    "estimate_text_tokens",
    "LoadGenerator",
]
