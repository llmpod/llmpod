"""操作标识常量（operation = 协议家族.端点面，恒两段，家族永不省略）。

operation 是请求管道全程贯穿的标识：路由声明（inference.py）→ 适配器索引
（ADAPTERS）→ 计费/亲和/落账（pricing / session_hash / request_log）。全仓
禁止散写操作字符串字面量，一律 import 本模块常量——typo 编译期即炸（照
permission 包先例）。

命名规约：
- 家族段 = wire 方言（openai / anthropic / 未来 jina 等）；
- 面段 = 受控词表（chat / responses / messages / count_tokens / embeddings /
  rerank，未来 images / stt / tts 照加）；点号只表达「家族.面」一种语义，
  不再兼作 URL 路径分隔符（历史值 chat.completions 的点曾混过两种语义）。
"""

from __future__ import annotations

# ── 单个操作常量 ──────────────────────────────────────────────────────────
OPENAI_CHAT = "openai.chat"
OPENAI_RESPONSES = "openai.responses"
OPENAI_EMBEDDINGS = "openai.embeddings"
OPENAI_RERANK = "openai.rerank"
ANTHROPIC_MESSAGES = "anthropic.messages"
ANTHROPIC_COUNT_TOKENS = "anthropic.count_tokens"
# 列出面（GET /v1/models）：只作拒绝指标标签用，无适配器、不落 request_log，
# 故不在 ALL_OPERATIONS 适配器对账集内
OPENAI_MODELS = "openai.models"

# ── 语义分组（成员逐个列出，不用推导式拼装） ────────────────────────────
# 生成式操作：计费按 prompt + completion 双段估算与结算（pricing 的 LLM 档）。
GENERATIVE_OPERATIONS: tuple[str, ...] = (
    OPENAI_CHAT,
    OPENAI_RESPONSES,
    ANTHROPIC_MESSAGES,
)

# 输入单段计费操作：全部 token 按输入价计（无 completion 段）。
INPUT_ONLY_OPERATIONS: tuple[str, ...] = (
    OPENAI_EMBEDDINGS,
    OPENAI_RERANK,
)

# 无会话语义操作：不参与前缀 hash 亲和（无消息序列可锚定）。
NO_SESSION_OPERATIONS: frozenset[str] = frozenset(
    {
        OPENAI_EMBEDDINGS,
        OPENAI_RERANK,
        ANTHROPIC_COUNT_TOKENS,
    }
)

# 引擎能对外声明的操作全集（引擎面 supported_operations 的取值域）。
ALL_OPERATIONS: tuple[str, ...] = (
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_RERANK,
    OPENAI_RESPONSES,
    ANTHROPIC_MESSAGES,
    ANTHROPIC_COUNT_TOKENS,
)

# 历史 operation 值 → 新值。存量回填（alembic）与旧值防御性识别共用同一张表，
# 线上标识自此只出新值。历史值说明：
#   chat.completions = URL 路径 / 换 .，openai 家族前缀省略；
#   responses / embeddings / rerank = 同上；
#   anthropic.* 当年就带了家族前缀，本就是新规约的形态，不变。
OPERATION_RENAMES: dict[str, str] = {
    "chat.completions": OPENAI_CHAT,
    "responses": OPENAI_RESPONSES,
    "embeddings": OPENAI_EMBEDDINGS,
    "rerank": OPENAI_RERANK,
    "models.list": OPENAI_MODELS,
}
