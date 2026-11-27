"""Coding Agent 的会话执行：一个会话内跑完整的多轮工具往返（ReAct 循环）。

与固定并发 / 阶梯的结构性差异：那两个模式的调度单位是一次请求（派发 → 结束即一行
样本）；agent 的调度单位是一个**会话**——会话内部串行执行多轮，每轮 = N 次强制工具
调用 + 1 次最终回答，消息历史逐轮增长。本模块只管「一个会话从头跑到尾」，同时最多
跑几个会话、总共跑几个由调度器（scheduler.run_session_pool）决定。

会话消息序列的演化（openai messages 数组，会话生命周期内持续追加）::

    [user(第 1 轮输入)]
      assistant(tool_calls=[t1])        # 第 1 轮第 1 次调用：tool_choice 强制指定工具
      tool(t1 结果, tool_call_id)       # 本地固定工具执行后回填
      assistant(tool_calls=[t2])        # 第 1 轮第 2 次调用：仍强制工具
      tool(t2 结果)
      assistant(最终回答)               # 第 1 轮第 N+1 次调用：tool_choice="none"
      user(第 2 轮输入)                 # 第 2 轮开始，历史继续增长
      ...

每次模型调用一行样本（``call_index`` 0..N，``is_tool_call`` 区分往返调用与最终回答）；
工具的本地执行不落样本、不计时（微秒级的本地函数，不是性能数据），其 token 体积体现
在下一次调用的输入增长与 usage 里。

终止条件（后两种记失败样本并终止该会话，其余会话不受影响；不补发请求追齐计划数）：

- 计划轮次全部完成 → 正常结束；
- 任一调用失败（HTTP / 超时 / 协议不符 / 工具协议失败）→ 该调用 failed，会话终止；
- 上下文预算超限 → 该调用 failed(context_limit)，会话终止——不静默截断历史，截断会
  改变缓存形态与负载真实性。

会话的活跃区间（第一次派发 → 最后一次请求结束，含工具执行与流间等待）由这里的两个
事件交采集器，是「对话并发数」窗口峰值的事件来源。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from llmpod.apps.manager.benchmark.contract import AgentConfig, CallResult, RequestSample
from llmpod.apps.manager.benchmark.loadgen import LoadGenerator, estimate_text_tokens
from llmpod.apps.manager.benchmark.stats import FAILED, SUCCEEDED, RunCollector

log = logging.getLogger("llmpod.apps.manager.benchmark.session")

# 固定工具：一个无副作用的「文件检索」函数，返回确定性内容
TOOL_NAME = "search_files"
TOOL_DEFINITION: dict = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": "在代码库里检索文件片段，返回与关键词匹配的文件内容",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词"},
            },
            "required": ["query"],
        },
    },
}
FORCE_TOOL_CHOICE: dict = {"type": "function", "function": {"name": TOOL_NAME}}

# 会话系统提示：reuse 策略下它在整个会话里稳定，是前缀缓存的复用主体之一
SYSTEM_PROMPT = (
    "You are a coding assistant working inside a repository. "
    "When asked to look something up, use the search_files tool. "
    "After you have gathered enough context, answer the user concisely."
)

# 错误类别（追加到驱动的那四个之上）
ERROR_TOOL_PROTOCOL = "tool_protocol"
# 工具调用的参数被输出上限截断：与「模型给的东西格式不对」分开记，报告里看的人需要知道
# 该调大 max_output_tokens，而不是去查请求格式
ERROR_TOOL_TRUNCATED = "tool_truncated"
ERROR_CONTEXT_LIMIT = "context_limit"

# vary 策略下注入每条 user 输入开头的会话噪声长度（token）。够长以保证各会话前缀不同、
# 又不至于明显改变输入长度；等长，所以各会话负载可比
NOISE_TOKENS = 24

# 上下文预算的记账口径。引擎校验的是「实际 prompt + 输出上限 ≤ 上限」，实际 prompt =
# 全部消息 + 聊天模板 + 工具定义。真机实测（Qwen 0.5B，8 轮 × 2 次往返）：引擎的真实
# prompt 比「逐条消息按文本估算」多 126 + 4.2 × 消息数——126 是工具定义（约 70）加
# 聊天模板的固定开销，4.2 是每条消息的结构包装（tool_calls 消息的 JSON 包装更重）。
# 估算得保守些：预算判「没超」而引擎判超，每个请求都会 400。
FIXED_PROMPT_OVERHEAD_TOKENS = 160  # 工具定义 + 聊天模板
MESSAGE_OVERHEAD_TOKENS = 12  # 每条消息的角色标记、分隔符、tool_calls 的 JSON 包装

# 发送函数：与驱动同形，由执行器注入（单测换成假的）
Send = Callable[[list[dict], dict | str | None, RequestSample, CallResult], Awaitable[None]]


@dataclass(slots=True)
class SessionPlan:
    """一个会话的执行参数（来自冻结配置 + 会话序号）。"""

    session_index: int
    config: AgentConfig
    max_output_tokens: int
    stream: bool
    reasoning_effort: str | None  # thinking 开启时的等级；关闭为 None
    context_limit: int | None  # 可信上下文上限；未登记为 None（不检查预算）
    uid_prefix: str  # 样本 request_uid 的前缀，保证全 run 内唯一


@dataclass(slots=True)
class SessionOutcome:
    """一个会话跑完后的结果。"""

    calls: int = 0  # 实际发出的模型调用数
    tool_executions: int = 0  # 本地工具执行次数
    terminated_early: bool = False  # 是否因失败而提前终止


@dataclass
class _History:
    """会话的消息历史与预算记账。

    ``estimated_tokens`` 从「固定开销」起算（工具定义 + 聊天模板，随每次请求一起发），
    之后逐条累加消息内容与每条的结构开销。
    """

    messages: list[dict] = field(default_factory=list)
    estimated_tokens: int = FIXED_PROMPT_OVERHEAD_TOKENS


async def run_session(
    plan: SessionPlan,
    *,
    generator: LoadGenerator,
    send: Send,
    collector: RunCollector,
    now_ms: Callable[[], float],
    sample_factory: Callable[[], RequestSample],
) -> SessionOutcome:
    """从头到尾跑一个会话。样本的创建与登记、会话起止事件都在这里。

    每次模型调用**定型之后才登记**：强制工具的调用要等工具协议解析完才知道最终状态
    （模型可能不按 tool_choice 返回、参数可能不是合法 JSON），登记早了失败的调用会被
    算成成功——采集器攒的是计数，改样本对象回滚不了。

    本协程被取消（用户停止）时：在途那次调用的样本由 ``send`` 记为「已取消」，这里把它
    登记进采集器后把取消向上传播——会话活跃区间的结束事件在 finally 里发，保证成对。
    """
    config = plan.config
    tools_enabled = config.tools.enabled
    round_trips = config.tools.round_trips if tools_enabled else 0
    outcome = SessionOutcome()
    history = _History()

    collector.session_started(now_ms())
    try:
        history.messages.append({"role": "system", "content": SYSTEM_PROMPT})
        history.estimated_tokens += estimate_text_tokens(SYSTEM_PROMPT) + MESSAGE_OVERHEAD_TOKENS

        for turn_index in range(config.turns):
            user_text = _user_input(generator, plan, turn_index)
            history.messages.append({"role": "user", "content": user_text})
            history.estimated_tokens += estimate_text_tokens(user_text) + MESSAGE_OVERHEAD_TOKENS

            # 每轮：前 N 次强制工具，最后一次禁止工具取最终回答
            for call_index in range(round_trips + 1):
                is_tool_call = call_index < round_trips
                sample = sample_factory()
                sample.session_index = plan.session_index
                sample.turn_index = turn_index
                sample.call_index = call_index
                sample.is_tool_call = is_tool_call
                sample.request_uid = f"{plan.uid_prefix}s{plan.session_index}t{turn_index}c{call_index}"

                if not _within_budget(history, plan):
                    _mark_context_limit(sample, plan, history.estimated_tokens, now_ms)
                    collector.record(sample)
                    outcome.terminated_early = True
                    return outcome

                result = CallResult()
                try:
                    await send(history.messages, _choice_for(is_tool_call), sample, result)
                except asyncio.CancelledError:
                    # send 已把样本记为「已取消」；登记后把取消传出去，让会话任务结束
                    collector.record(sample)
                    raise
                outcome.calls += 1

                if sample.status != SUCCEEDED:
                    collector.record(sample)
                    outcome.terminated_early = True
                    return outcome
                if not is_tool_call:
                    # 最终回答：追加进历史，本轮结束
                    _append_assistant_text(history, result.content)
                    collector.record(sample)
                    break

                # 强制工具的调用：先解析工具协议，定型后再登记
                protocol_error = _check_tool_protocol(result)
                if protocol_error is not None:
                    error_kind, detail = protocol_error
                    _mark_failed(sample, error_kind, detail)
                    collector.record(sample)
                    outcome.terminated_early = True
                    return outcome
                collector.record(sample)
                _append_assistant_tool_calls(history, result.tool_calls)
                for call in result.tool_calls:
                    tool_output = generator.tool_result(
                        plan.session_index, turn_index, call_index, config.tools.result_tokens
                    )
                    outcome.tool_executions += 1
                    history.messages.append({"role": "tool", "tool_call_id": call.id, "content": tool_output})
                    history.estimated_tokens += estimate_text_tokens(tool_output) + MESSAGE_OVERHEAD_TOKENS
        return outcome
    finally:
        collector.session_ended(now_ms())


def _check_tool_protocol(result: CallResult) -> tuple[str, str] | None:
    """强制工具的调用返回后，检查它是否按工具协议给出了可执行的调用。

    返回 None 表示合规；否则返回 (错误类别, 失败说明)。要求：至少一个调用、每个调用有
    名字、参数是合法的 JSON 对象。缺失 id 不算错——回填时用空 id，由模型侧决定是否接受。

    参数解析不出来且这次响应是被输出上限截断的（``finish_reason = length``），说明模型
    还没写完就被掐断了，归 ``tool_truncated``；其余归 ``tool_protocol``。两类混在一起
    时看报告的人会以为请求格式写错了，实际只需要调大输出上限。
    """
    if not result.tool_calls:
        if result.finish_reason == "length":
            return ERROR_TOOL_TRUNCATED, "输出被上限截断，模型没来得及给出工具调用"
        return ERROR_TOOL_PROTOCOL, "模型没有按 tool_choice 返回工具调用"
    truncated = result.finish_reason == "length"
    for call in result.tool_calls:
        if not call.name:
            if truncated:
                return ERROR_TOOL_TRUNCATED, "输出被上限截断，工具调用不完整（缺少函数名）"
            return ERROR_TOOL_PROTOCOL, "工具调用缺少函数名"
        try:
            parsed = json.loads(call.arguments) if call.arguments else {}
        except ValueError:
            if truncated:
                return (
                    ERROR_TOOL_TRUNCATED,
                    f"输出被上限截断，工具参数不完整: {call.arguments[:120]!r}",
                )
            return ERROR_TOOL_PROTOCOL, f"工具参数不是合法 JSON: {call.arguments[:120]!r}"
        if not isinstance(parsed, dict):
            if truncated:
                return ERROR_TOOL_TRUNCATED, f"输出被上限截断，工具参数不是完整的 JSON 对象: {call.arguments[:120]!r}"
            return ERROR_TOOL_PROTOCOL, f"工具参数不是 JSON 对象: {call.arguments[:120]!r}"
    return None


def _mark_context_limit(sample: RequestSample, plan: SessionPlan, history_tokens: int, now_ms) -> None:
    """上下文预算超限：这次调用没有发出去，记一条失败样本后终止会话。"""
    stamp = now_ms()
    sample.dispatch_ms = stamp
    sample.end_ms = stamp
    sample.status = FAILED
    sample.error_kind = ERROR_CONTEXT_LIMIT
    sample.error_detail = (
        f"会话历史约 {history_tokens} token + 输出上限 {plan.max_output_tokens} "
        f"超过模型上下文上限 {plan.context_limit}，会话终止"
    )


def _mark_failed(sample: RequestSample, error_kind: str, detail: str) -> None:
    sample.status = FAILED
    sample.error_kind = error_kind
    sample.error_detail = detail


# ---------------------------------------------------------------------------
# 消息历史的构造与预算
# ---------------------------------------------------------------------------
def _user_input(generator: LoadGenerator, plan: SessionPlan, turn_index: int) -> str:
    """一轮的 user 输入。``vary`` 策略在最前面放会话专属的等长噪声。

    网关会话亲和按「每条非垫场消息」各算一个边界哈希、查时从最长往回取首个命中。
    ``vary`` 要让同一会话的各轮请求**不**被吸到同一端点，就必须让第一条非垫场消息
    （第一轮的 user 输入）在各会话之间不同——噪声放在每条 user 输入的最前面即可。
    """
    text = generator.turn_input(plan.session_index, turn_index)
    if plan.config.prefix_cache == "vary":
        noise = generator.session_noise(plan.session_index, NOISE_TOKENS)
        return f"{noise} {text}"
    return text


def _choice_for(is_tool_call: bool) -> dict | str:
    """这次调用的 tool_choice。

    强制工具的调用：``{"type": "function", "function": {"name": ...}}``；最终回答：
    ``"none"``。工具关闭时全程 ``"none"``——请求里仍带工具定义（上下文预算的固定开销
    按它计入），但明确禁止模型调用；不发 ``"none"`` 的话，官方默认是 ``"auto"``，
    模型可以自行决定发起工具调用，这类调用会被当成最终回答，报告里看不出异常。
    """
    if is_tool_call:
        return FORCE_TOOL_CHOICE
    return "none"


def _within_budget(history: _History, plan: SessionPlan) -> bool:
    """当前全部消息 + 输出上限 是否仍在模型的上下文上限内。上限未登记时不检查。"""
    if plan.context_limit is None:
        return True
    return history.estimated_tokens + plan.max_output_tokens <= plan.context_limit


def _append_assistant_text(history: _History, content: str) -> None:
    history.messages.append({"role": "assistant", "content": content})
    history.estimated_tokens += estimate_text_tokens(content) + MESSAGE_OVERHEAD_TOKENS


def _append_assistant_tool_calls(history: _History, calls: list) -> None:
    """把模型返回的工具调用原样追加为 assistant 消息（回填 tool 结果时按 id 对应）。"""
    history.messages.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
                for call in calls
            ],
        }
    )
    history.estimated_tokens += (
        sum(estimate_text_tokens(call.arguments) + estimate_text_tokens(call.name) for call in calls)
        + MESSAGE_OVERHEAD_TOKENS
    )


def tool_definitions() -> list[dict]:
    """请求里带的工具定义。"""
    return [TOOL_DEFINITION]


__all__ = [
    "TOOL_NAME",
    "TOOL_DEFINITION",
    "ERROR_TOOL_PROTOCOL",
    "ERROR_TOOL_TRUNCATED",
    "ERROR_CONTEXT_LIMIT",
    "SessionPlan",
    "SessionOutcome",
    "run_session",
    "tool_definitions",
]
