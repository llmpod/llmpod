"""计费纯函数：真实费用（compute_cost）与预扣估算（estimate_cost）。

单位：元（Decimal）。定价口径 = 每百万 token（per_mtok）——生成类（chat /
responses / messages / TTS speech）按输入输出双段；embeddings/rerank 全量
token 按输入价（input 是唯一输入 token 单价列）。多模态两族另立口径：
STT（transcriptions/translations）按秒（Route.stt_price_per_second）；文生图
（generations/edits）按张 × 尺寸区间档（Route.image_tiers，按最长边归档，
预扣按请求 n，结算按有效成品数且不超过 n）。估算用启发式：ASCII/4 +
非 ASCII×1（CJK 取 1 为安全高估），completion 兜底 max_tokens 或 4096
（o1 等模型不支持 max_tokens，无值时给大兜底防欠扣）。STT 预扣优先按文件
解析时长，未知时按 16 KB/s 暂估。字节估算不参与最终结算。

计量列推导（``metering_columns``）：多模态计量列的落账口径也收在本模块——
管道零图档/秒数知识，计费与计量同源不漂移。
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from decimal import Decimal

from llmpod.apps.proxyserver.image_size import normalized_size
from llmpod.apps.proxyserver.snapshot import RouteEntry
from llmpod.apps.proxyserver.usage_cache import (
    extract_cached_tokens,
    extract_reasoning_tokens,
    normalize_anthropic_usage,
    token_count,
    usage_totals,
)
from llmpod.config.enums import UsageSource
from llmpod.models.request_log import IMAGE_SIZE_MAX_CHARS
from llmpod.config.operations import (
    ANTHROPIC_MESSAGES,
    GENERATIVE_OPERATIONS,
    IMAGE_OPERATIONS,
    INPUT_ONLY_OPERATIONS,
    OPENAI_AUDIO_SPEECH,
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_RESPONSES,
    OPENAI_RERANK,
    TRANSCRIPTION_OPERATIONS,
)


_MT = Decimal(1_000_000)
_DEFAULT_COMPLETION_EST = 4096


def compute_cost(entry: RouteEntry, operation: str, usage: dict | None) -> Decimal | None:
    """按真实 usage 计算费用（元）。未配置定价或 usage 为空 → None（不计费）。

    多模态三个族的新增分支：
    - 转写/翻译：按秒（usage 的 ``seconds`` 键，× ``stt_price_per_second``）；
    - speech：token 双段（input=文本+参考音频条件帧，output=生成音频 token），
      复用 per_mtok 两列——TTS 已归 GENERATIVE_OPERATIONS，走 LLM 档；
    - images：按成品张数 × 尺寸档，自动尺寸按实际交付分组。
    """
    if not usage:
        return None
    if operation == ANTHROPIC_MESSAGES:
        usage = normalize_anthropic_usage(usage)
    if operation in TRANSCRIPTION_OPERATIONS:
        return _seconds_cost(entry.stt_price_per_second, usage)
    if operation in IMAGE_OPERATIONS:
        return _images_cost(entry.image_tiers, usage)
    if operation in GENERATIVE_OPERATIONS:
        return _compute_llm_cost(entry, usage)
    # embeddings / rerank：input-only 操作，全量 token 按输入价计
    if operation in INPUT_ONLY_OPERATIONS:
        return _input_only_cost(entry.input_price_per_mtok, usage)
    return None


def _compute_llm_cost(entry: RouteEntry, usage: dict) -> Decimal | None:
    if (
        entry.input_price_per_mtok is None
        and entry.output_price_per_mtok is None
        and entry.cached_input_price_per_mtok is None
    ):
        return None
    prompt, completion, _total = usage_totals(usage)
    cached = extract_cached_tokens(usage)
    # 缓存命中部分独立计价：命中按 cached 价，未配置（None）回退全价；未上报全量按输入价
    cached_billed = cached if (cached is not None and entry.cached_input_price_per_mtok is not None) else 0
    uncached_prompt = prompt - cached_billed
    cost = Decimal(0)
    if uncached_prompt > 0 and entry.input_price_per_mtok is not None:
        cost += Decimal(uncached_prompt) / _MT * entry.input_price_per_mtok
    if cached_billed > 0:
        cost += Decimal(cached_billed) / _MT * entry.cached_input_price_per_mtok
    if entry.output_price_per_mtok is not None:
        cost += Decimal(completion) / _MT * entry.output_price_per_mtok
    return cost


def _input_only_cost(price: Decimal | None, usage: dict) -> Decimal | None:
    if price is None:
        return None
    # 优先 prompt/input；只报 total_tokens 的上游（部分 rerank/embeddings）也要计费，
    # 否则计量计 token、计费却为 0（免费调用）
    tokens = usage.get("prompt_tokens") or usage.get("input_tokens") or usage.get("total_tokens") or 0
    return Decimal(tokens) / _MT * price


def stt_usage_seconds(usage: dict | None) -> int | float | None:
    """有效的秒数信号含 0，排除布尔值、非有限值和超出 stt_seconds 列精度的值。"""
    seconds = usage.get("seconds") if usage else None
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 <= seconds <= 9_999_999.999:
        return seconds
    return None


def _seconds_cost(price: Decimal | None, usage: dict) -> Decimal | None:
    """STT 按秒计费（usage 的 ``seconds`` 键，适配器从上游 usage / verbose duration 归一）。"""
    seconds = stt_usage_seconds(usage)
    if price is None or not seconds:
        return None
    return Decimal(str(seconds)) * price


def stt_settle_seconds(
    operation: str, usage: dict | None, payload: dict | None, *, local_vllm: bool = False
) -> tuple[int | float | None, UsageSource]:
    """计量不依赖定价。断流时调用方不提供文件，避免按完整音频补算。"""
    if operation not in TRANSCRIPTION_OPERATIONS:
        return None, UsageSource.MISSING
    reported = stt_usage_seconds(usage)
    files = [m for m in (payload or {}).get("__files") or [] if isinstance(m, dict) and m.get("field") == "file"]
    media = stt_usage_seconds(files[0]) if len(files) == 1 else None
    if reported is None:
        return (media, UsageSource.MEDIA) if media is not None else (None, UsageSource.MISSING)

    # 本地 vLLM 的普通 JSON 用 ceil(duration)，详细格式上报小数。仅在主文件时长
    # 能核对该取整值时还原精度，保留显式零、不同口径和外部供应商的计量。
    upstream = (usage or {}).get("upstream_usage") or {}
    if (
        local_vllm
        and upstream.get("type") == "duration"
        and upstream.get("seconds") == reported
        and media is not None
        and 0 < media < reported
        and reported == math.ceil(media)
    ):
        return media, UsageSource.MEDIA
    return reported, UsageSource.UPSTREAM


# 请求和成品都没有可用尺寸时，沿用原有的 1024 档估算。
_DEFAULT_LONGEST_EDGE = 1024


def match_image_tier(tiers, size) -> tuple[dict | None, int | None]:
    """尺寸 →（命中的档, 档的最长边上界）。

    命中规则：最长边落进**最小可容纳**的有界档（``until_edge`` ≥ 最长边中取
    最小的）；全部有界档都容纳不下时落无上界末档（无 ``until_edge`` 上界的档）。无档表
    / 超界且没有无上界末档 → (None, None)（不计费——档表是定价配置，覆盖不全属配置
    责任，计费侧不猜测）。返回的上界供 request_log 回写对账（无上界末档的上界为
    None）。
    """
    if not isinstance(tiers, list) or not tiers:
        return None, None
    dimensions = normalized_size(size)
    edge = max(map(int, dimensions.split("x"))) if dimensions else _DEFAULT_LONGEST_EDGE
    best: dict | None = None
    top: dict | None = None
    for tier in tiers:
        if not isinstance(tier, dict):
            continue
        until = tier.get("until_edge")
        if until is None:
            top = tier
        elif isinstance(until, int) and edge <= until:
            if best is None or until < best["until_edge"]:
                best = tier
    if best is not None:
        return best, best["until_edge"]
    return top, None


def _tier_price(tier: dict | None) -> Decimal | None:
    """档的每张单价（元）→ Decimal；档缺 price 或不可解析 → None（该档不计费）。"""
    if tier is None:
        return None
    try:
        price = Decimal(str(tier.get("price")))
    except Exception:
        return None
    return price if price.is_finite() and price >= 0 else None


def _image_groups(usage: dict) -> dict:
    # 显式尺寸和旧版 usage 只有请求尺寸，自动尺寸由适配器按终图分组。
    sizes = usage.get("image_sizes")
    if isinstance(sizes, dict) and sizes:
        return sizes
    return {normalized_size(usage.get("image_size")): usage["images"]}


def _images_cost(tiers, usage: dict) -> Decimal | None:
    count = usage.get("images")
    if not isinstance(count, int) or count <= 0:
        return None
    total: Decimal | None = None
    for size, delivered in _image_groups(usage).items():
        tier, _ = match_image_tier(tiers, size)
        price = _tier_price(tier)
        if price is not None:
            total = (total or Decimal(0)) + delivered * price
    return total


def metering_columns(entry: RouteEntry | None, usage: dict | None):
    """计量列保留请求原始 size。成品跨多个档时单一档位列留空。"""
    seconds = stt_usage_seconds(usage)
    stt_seconds = Decimal(str(seconds)) if seconds else None
    image_count = usage.get("images") if usage and isinstance(usage.get("images"), int) else None
    image_size_tier = None
    if image_count is not None and entry is not None and usage:
        bounds = {match_image_tier(entry.image_tiers, size)[1] for size in _image_groups(usage)}
        if len(bounds) == 1:
            image_size_tier = bounds.pop()
    raw_size = usage.get("image_size") if usage else None
    # 客户端可控的原始 size 串按 request_log 列宽截断：落账 fire-and-forget，
    # 超宽 INSERT 被拒会丢整行计量（钱包已扣）——宁可串截断，不可丢计量
    image_size = raw_size[:IMAGE_SIZE_MAX_CHARS] if isinstance(raw_size, str) and raw_size else None
    return stt_seconds, image_count, image_size_tier, image_size


def parse_image_count(value: object) -> int | None:
    """将 JSON 和表单中的正整张数归一，计量列为 PostgreSQL integer。"""
    if isinstance(value, str):
        # 表单上游也接受 +3、3.0 等整数写法。不要经 float 转换丢失精度。
        match = re.fullmatch(r"[+]?(\d+)(?:[.]0+)?", value.strip())
        if not match:
            return None
        try:
            value = int(match[1])
        except ValueError:
            return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) is int and 0 < value <= 2_147_483_647:
        return value
    return None


def image_request_count(payload: dict) -> int:
    """预扣和交付结算共用请求张数，缺省 1。非法显式值在入口拒绝。"""
    return parse_image_count(payload.get("n")) or 1


# 仅供未知格式预扣估算，约为 128 kbps 文件每秒的字节数。
_EST_BYTES_PER_SECOND = 16_000


def estimate_stt_seconds(payload: dict | None) -> float:
    """multipart 预扣优先按文件解析时长，缺少时长时才用字节数暂估。"""
    if not payload:
        return 0.0
    total = 0.0
    for meta in payload.get("__files") or []:
        if not isinstance(meta, dict):
            continue
        seconds = stt_usage_seconds(meta)
        if seconds is not None:
            total += seconds
        elif isinstance(meta.get("size"), int):
            total += meta["size"] / _EST_BYTES_PER_SECOND
    return total


def estimate_cost(entry: RouteEntry, operation: str, payload: dict | None, est_prompt: int | None = None) -> Decimal:
    """请求前估算费用（预扣用）：粗估 prompt + 预估 completion，偏大防透支。

    ``est_prompt`` 可传入已算好的输入 token 预估（配额判定与预扣共用一次计算）；
    缺省自行计算。"""
    if not payload:
        return Decimal(0)
    est_prompt = est_prompt if est_prompt is not None else estimate_prompt_tokens(payload, operation)
    if operation in GENERATIVE_OPERATIONS:
        cost = Decimal(0)
        if entry.input_price_per_mtok is not None:
            cost += Decimal(est_prompt) / _MT * entry.input_price_per_mtok
        est_completion = _extract_max_tokens(payload) or _DEFAULT_COMPLETION_EST
        if entry.output_price_per_mtok is not None:
            cost += Decimal(est_completion) / _MT * entry.output_price_per_mtok
        return cost
    if operation in INPUT_ONLY_OPERATIONS and entry.input_price_per_mtok is not None:
        return Decimal(est_prompt) / _MT * entry.input_price_per_mtok
    if operation in TRANSCRIPTION_OPERATIONS and entry.stt_price_per_second is not None:
        return Decimal(str(estimate_stt_seconds(payload))) * entry.stt_price_per_second
    if operation in IMAGE_OPERATIONS:
        if normalized_size(payload.get("size")):
            tier, _ = match_image_tier(entry.image_tiers, payload["size"])
            price = _tier_price(tier)
        else:
            # 自动尺寸下最高单价未必在最大尺寸档。
            prices = (_tier_price(t) for t in entry.image_tiers or [] if isinstance(t, dict))
            price = max((p for p in prices if p is not None), default=None)
        if price is None:
            return Decimal(0)
        return Decimal(image_request_count(payload)) * price
    return Decimal(0)


def estimate_prompt_tokens(payload: dict, operation: str) -> int:
    """按操作口径粗估输入 token（配额 precheck 与预扣估算共用同一口径）。"""
    return _text_token_estimate(_extract_input_text(payload, operation))


def complete_chat_usage(
    usage: dict | None, body: dict, output_parts: Iterable[str], *, interrupted: bool = False
) -> tuple[dict, bool]:
    """Chat 两种响应共用结算口径。只改内部副本，保留上游响应和明细。"""
    result = dict(usage) if isinstance(usage, dict) else {}
    input_tokens = result.pop("input_tokens", None)
    output_tokens = result.pop("output_tokens", None)
    prompt = token_count(result.get("prompt_tokens"))
    if prompt is None:
        prompt = token_count(input_tokens)
    completion = token_count(result.get("completion_tokens")) or token_count(output_tokens) or 0
    total = token_count(result.get("total_tokens"))
    estimated = False

    # 先用上游总数补缺失的一段，避免以文本估算覆盖可精确还原的计量。
    if total and prompt is not None and not completion and total > prompt:
        completion = total - prompt
    if total and prompt is None and completion:
        if total >= completion:
            prompt = total - completion
        else:
            total = None  # 矛盾的总数不能截掉已上报的输出。

    if not completion or interrupted:
        # 上游推理明细属于输出子集，只能作下界，不能再加一次。
        output = max(estimate_text_tokens("".join(output_parts)), extract_reasoning_tokens(result) or 0)
        if output > completion:
            completion = output
            estimated = True
    if prompt is None:
        if total and not interrupted:
            # 仅有总量时按输出文本估算拆分，保证配额仍按原总量结算。
            cached = extract_cached_tokens(result) or 0
            completion = min(completion, max(0, total - cached))
            prompt = total - completion
            estimated = True
        elif completion:
            prompt = max(estimate_prompt_tokens(body, OPENAI_CHAT), extract_cached_tokens(result) or 0)
            estimated = True
        else:
            prompt = 0

    result.update(prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion)
    return result, estimated


def estimate_text_tokens(text: str) -> int:
    """按已交付文本估算输出 Token，用于缺报或断流结算。"""
    return _text_token_estimate(text)


def _text_token_estimate(text: str) -> int:
    """文本 → token 粗估：ASCII 4 字符≈1 token（isascii 快路径整串判定）；
    非 ASCII（CJK 等）按 1 token 计，宁高勿低。"""
    if not text:
        return 0
    if text.isascii():
        return math.ceil(len(text) / 4)
    # 编码器一次扫描，每个 ASCII 字符留下一个字节，其余码点（含孤立代理项）由长度差计入。
    ascii_chars = len(text.encode("ascii", errors="ignore"))
    non_ascii = len(text) - ascii_chars
    return math.ceil(ascii_chars / 4) + non_ascii


def _extract_max_tokens(payload: dict) -> int | None:
    # responses 用 max_output_tokens（chat 家族是 max_tokens / max_completion_tokens）
    for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
        v = payload.get(key)
        if isinstance(v, int) and v > 0:
            return v
    return None


def _extract_input_text(payload: dict, operation: str) -> str:
    if operation == OPENAI_EMBEDDINGS:
        return _input_field_to_text(payload.get("input"))
    if operation == OPENAI_RERANK:
        # query 非字符串按空计（同族口径，防 truthy 的 list/dict 进 join 炸 500）
        query = payload.get("query")
        parts = [query if isinstance(query, str) else ""]
        docs = payload.get("documents")
        if isinstance(docs, list):
            parts.extend(str(d) for d in docs)
        return "".join(parts)
    if operation == OPENAI_RESPONSES:
        # Responses：instructions（system 语义，顶层）+ input 项列表/字符串；
        # instructions 非字符串按空计（同族口径）
        instructions = payload.get("instructions")
        parts = [instructions if isinstance(instructions, str) else ""]
        parts.append(_responses_input_text(payload.get("input")))
        return "".join(parts)
    if operation == OPENAI_AUDIO_SPEECH:
        # TTS 的输入是待合成文本（token 口径计费的输入段；参考音频走扩展字段，
        # 无文本可估——预扣偏小由结算补）；非字符串形态按空计（同族分支口径，
        # 防 truthy 的 int/list 进 isascii 炸 500）
        text = payload.get("input")
        return text if isinstance(text, str) else ""
    if operation in IMAGE_OPERATIONS or operation in TRANSCRIPTION_OPERATIONS:
        # 文生图的提示词 / 转写的引导 prompt（TPM 与配额的 token 占位信号，
        # 计费本身走图档表 / 按秒）；非字符串形态按空计（同上）
        prompt = payload.get("prompt")
        return prompt if isinstance(prompt, str) else ""
    # openai.chat / anthropic.messages：system + messages content。
    # anthropic 的 system 允许字符串或内容块数组两种形态，统一走 _content_to_text。
    parts = [_content_to_text(payload.get("system"))]
    for msg in payload.get("messages") or []:
        if isinstance(msg, dict):
            parts.append(_content_to_text(msg.get("content")))
    return "".join(parts)


def _responses_input_text(inp) -> str:
    """Responses ``input`` 字段 → 文本（预扣估算口径，宽松不精确）。

    字符串直取（单轮）；项列表逐项抽：消息项的 content（字符串或内容块数组）、
    function_call 的 arguments、function_call_output 的 output。加密推理项
    （encrypted_content）不计——密文长度与 token 数无关，宁少勿多（预扣偏大靠
    completion 兜底补）。
    """
    if isinstance(inp, str):
        return inp
    if not isinstance(inp, list):
        return ""
    parts: list[str] = []
    for item in inp:
        if not isinstance(item, dict):
            continue
        parts.append(_content_to_text(item.get("content")))
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            parts.append(arguments)
        parts.append(_content_to_text(item.get("output")))
    return "".join(parts)


def _content_to_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict):
                # Anthropic tool_result.content 也可以是一组内容块。
                out.append(_content_to_text(part.get("text") or part.get("content")))
        return "".join(out)
    return ""


def _input_field_to_text(inp) -> str:
    if isinstance(inp, str):
        return inp
    if isinstance(inp, list):
        return "".join(str(x) for x in inp)
    return ""
