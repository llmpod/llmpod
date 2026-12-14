"""usage 口径归一：缓存/推理 token 提取 + prompt/completion/total 三段抽取。

口径：OpenAI chat = prompt_tokens_details.cached_tokens（顶层 cached_tokens 兜底）；
Responses = input_tokens_details.cached_tokens（input_tokens 已含 cached，不做
求和——anthropic 的「三项求和」口径在这里会把 cached 双计）；Anthropic =
cache_read_input_tokens。缺失 → None（未知）与 0（明确无命中）区分。
token 三段以 prompt_tokens/input_tokens 同义对取值，total 缺失按两段之和补。
"""

from __future__ import annotations


def _as_int(v) -> int | None:
    """宽松转 int：bool 排除、数值字符串可转、其余 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            return None
    return None


def usage_totals(usage: dict | None) -> tuple[int, int, int]:
    """从 usage dict 抽 (prompt, completion, total)；三处消费方（落账/指标）共用本口径。

    openai 与 anthropic 字段名同义对取值，total 缺失按 prompt+completion 补。
    """
    usage = usage or {}
    prompt = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
    completion = usage.get("completion_tokens") or usage.get("output_tokens") or 0
    total = usage.get("total_tokens") or (prompt + completion)
    return prompt, completion, total


def extract_cached_tokens(usage: dict | None) -> int | None:
    """从 usage dict 提取缓存命中 token 数；引擎未上报 → None。"""
    if not isinstance(usage, dict):
        return None

    # Chat、Responses、音频接口的明细字段名不同。多个同义字段并存时，优先采用 Chat 口径。
    for details_key in ("prompt_tokens_details", "input_tokens_details", "input_token_details"):
        details = usage.get(details_key)
        if isinstance(details, dict) and "cached_tokens" in details:
            v = _as_int(details["cached_tokens"])
            if v is not None and v >= 0:
                return v
            return None

    if "cached_tokens" in usage:
        v = _as_int(usage["cached_tokens"])
        if v is not None and v >= 0:
            return v
        return None

    if "cache_read_input_tokens" in usage:
        v = _as_int(usage["cache_read_input_tokens"])
        if v is not None and v >= 0:
            return v
        return None

    return None


def extract_reasoning_tokens(usage: dict | None) -> int | None:
    """从 usage dict 提取推理 token 数（Responses 的 output_tokens_details.reasoning_tokens）。

    Responses 的 output_tokens 已含推理 token（计费整量按输出价），此值仅是
    request_log.reasoning_tokens 落账明细；该列只在 responses 面回填——只认
    output_tokens_details 键，chat 面的 completion_tokens_details 同名字段不读
    （返回 None）。未上报 → None。
    """
    if not isinstance(usage, dict):
        return None
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and "reasoning_tokens" in details:
        v = _as_int(details["reasoning_tokens"])
        if v is not None and v >= 0:
            return v
    return None


def normalize_anthropic_usage(usage: dict | None) -> dict | None:
    """保留 Anthropic 原字段，同时补齐网关使用的全量输入/总 token 口径。

    Anthropic 的 input_tokens 只含未缓存部分；缓存写入和读取是另外两项。
    这个函数可重复调用，prompt_tokens 始终从原始三项计算。
    """
    if not isinstance(usage, dict):
        return usage
    result = dict(usage)
    if "input_tokens" in result:
        result["prompt_tokens"] = sum(
            max(0, _as_int(result.get(name)) or 0)
            for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
    if "prompt_tokens" in result and "output_tokens" in result:
        # output_tokens 与输入项同样过 _as_int：上游偶发报数值字符串时不致 TypeError
        result["total_tokens"] = result["prompt_tokens"] + (_as_int(result.get("output_tokens")) or 0)
    return result


# 落库只接受协议定义的计数与时长。限制键集合和嵌套层数，避免把提示词、
# 音频等通过供应商自定义 usage 字段写到不受请求快照开关控制的计量表。
_TOKEN_COUNTS = (
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "text_tokens",
    "image_tokens",
    "audio_tokens",
    "reasoning_tokens",
    "accepted_prediction_tokens",
    "rejected_prediction_tokens",
)
_TOKEN_DETAILS = (
    "input_token_details",
    "output_token_details",
    "input_tokens_details",
    "output_tokens_details",
    "prompt_tokens_details",
    "completion_tokens_details",
    "cached_tokens_details",
)


def upstream_metrics(raw: object, *, depth: int = 0) -> dict:
    """上游多模态用量的安全子集。保留缺省和显式零的区别，不合成总数。"""
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key in _TOKEN_COUNTS:
        value = _as_int(raw.get(key))
        if value is not None and 0 <= value <= 2_147_483_647:
            result[key] = value
    if depth < 2:
        for key in _TOKEN_DETAILS if depth == 0 else ("cached_tokens_details",):
            if details := upstream_metrics(raw.get(key), depth=depth + 1):
                result[key] = details
    if depth == 0:
        if raw.get("type") in ("tokens", "duration"):
            result["type"] = raw["type"]
        for key in ("seconds", "duration"):
            value = raw.get(key)
            if type(value) in (float, int) and 0 <= value <= 9_999_999.999:
                result[key] = value
    return result
