"""单请求执行（三种模式共用）：构造请求 → 发送 → 按事件计时 → 产出样本记录。

驱动是网关的一个普通客户端，走完整数据面管道。它只负责**一次模型请求**的生命周期，
不知道自己在哪种模式下跑——会话、轮次、阶段这些维度由调度器填进样本的归位字段后
再交进来。

计时用调用方给的时钟 ``now_ms()``（「此刻相对 run 起点的毫秒偏移」，单调）。

取消语义：本协程被取消（用户停止测试）时，样本记为「已取消」而不是「失败」——用户
主动取消不是模型故障，不进成功率分母；随后取消照常向上传播。

样本是**就地修改**的：协程被取消时没法返回值，调用方要能在取消之后读到这条样本。

调用方可以再传一个 ``CallResult`` 当 ``sink``：传了，驱动就把这次响应的完整内容
（回答文本、思考内容、聚合后的工具调用、结束原因）攒进去——Coding Agent 的会话
执行器靠它决定下一步。固定并发 / 阶梯只采样，不传。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Callable

import httpx

from llmpod.apps.manager.benchmark.contract import CallResult, RequestSample
from llmpod.apps.manager.benchmark.loadgen import estimate_text_tokens
from llmpod.apps.manager.benchmark.protocol.openai import (
    CHAT_COMPLETIONS_PATH,
    ProtocolShapeError,
    StreamEventKind,
    ToolCallAccumulator,
    build_chat_payload,
    iter_chat_stream,
    parse_chat_completion,
)
from llmpod.apps.proxyserver.usage_cache import extract_cached_tokens, usage_totals

# 错误类别词表
ERROR_HTTP_STATUS = "http_status"  # 网关回了非 2xx（含网关自己的超时与熔断）
ERROR_TIMEOUT = "timeout"  # 读超时，或单请求总墙钟耗尽
ERROR_CONNECT = "connect"  # 没能建立连接、连接池等待超时
ERROR_PROTOCOL = "protocol"  # 响应不是可识别的协议形状，或流在结束标记前中断

# 错误详情的截断长度：够看出是哪类网关/上游报错，又不把整段错误页塞进汇总
_DETAIL_MAX_CHARS = 300

# 流式响应的 MIME 类型（网关固定回 text/event-stream）
_EVENT_STREAM_PREFIX = "text/event-stream"

# 建连之后传输层中途断开等（httpx.HTTPError 里既不是超时也不是建连失败的那些）
_CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)
# 请求本身发不出去（URL 非法等）：与建连失败同归一类，都是「没到网关」
_SEND_ERRORS = (httpx.InvalidURL, httpx.UnsupportedProtocol)


@dataclass(frozen=True, slots=True)
class RequestSpec:
    """一次模型请求的输入。

    ``tools`` / ``tool_choice`` / ``reasoning_effort`` 只有 Coding Agent 会话会用到，
    其余模式留空，请求体里不会出现这些字段。
    """

    model: str
    messages: list[dict]
    max_tokens: int
    stream: bool
    tools: list[dict] | None = None
    tool_choice: dict | str | None = None
    reasoning_effort: str | None = None


async def execute_request(
    client: httpx.AsyncClient,
    spec: RequestSpec,
    sample: RequestSample,
    *,
    now_ms,
    request_seconds: float,
    sink: CallResult | None = None,
    on_stream_tokens: Callable[[float, int], None] | None = None,
) -> None:
    """发送一个请求并把结果写进 ``sample``；传了 ``sink`` 就把完整响应攒进去。

    ``request_seconds`` 是单请求总墙钟，由这里的 ``asyncio.timeout`` 强制：到点计失败，
    不自动重试。

    ``on_stream_tokens(到达时刻偏移, 估算 token 数)`` 是实时层的出口：流式每个内容
    增量到达即回调一次（时刻与首 / 末内容时刻同一时钟），供采集器不等请求结束就
    入账。非流式没有增量，不会回调。
    """
    payload = build_chat_payload(
        model=spec.model,
        messages=spec.messages,
        max_tokens=spec.max_tokens,
        stream=spec.stream,
        tools=spec.tools,
        tool_choice=spec.tool_choice,
        reasoning_effort=spec.reasoning_effort,
    )
    result = sink if sink is not None else CallResult()
    sample.dispatch_ms = now_ms()
    try:
        try:
            async with asyncio.timeout(request_seconds):
                if spec.stream:
                    await _execute_stream(client, payload, sample, result, now_ms, on_stream_tokens)
                else:
                    await _execute_json(client, payload, sample, result)
        except TimeoutError:
            # 总墙钟耗尽。asyncio.timeout 在退出时把内部的取消转成 TimeoutError，所以这个
            # except 必须套在 with 外面——写进 with 块会被先当成「本协程被取消」
            _mark_failed(sample, ERROR_TIMEOUT, f"单请求总墙钟 {request_seconds:.0f} 秒耗尽")
    except asyncio.CancelledError:
        sample.status = "cancelled"
        sample.error_kind = None
        sample.http_status = None
        raise
    except httpx.TimeoutException as e:
        _mark_failed(sample, ERROR_TIMEOUT, f"网关在读超时内没有返回数据（{type(e).__name__}）")
    except (*_CONNECT_ERRORS, *_SEND_ERRORS) as e:
        _mark_failed(sample, ERROR_CONNECT, f"无法把请求送到网关（{type(e).__name__}: {e}）")
    except httpx.HTTPError as e:
        # 建连之后的传输层故障（对端中途断开等）：响应不完整，归协议类
        _mark_failed(sample, ERROR_PROTOCOL, f"传输中断（{type(e).__name__}: {e}）")
    except ProtocolShapeError as e:
        _mark_failed(sample, ERROR_PROTOCOL, str(e))
    finally:
        sample.end_ms = now_ms()
        sample.finish_reason = result.finish_reason
        sample.saw_reasoning = bool(result.reasoning)
        if sample.error_detail is not None and len(sample.error_detail) > _DETAIL_MAX_CHARS:
            sample.error_detail = sample.error_detail[:_DETAIL_MAX_CHARS] + "…"


async def _execute_stream(
    client: httpx.AsyncClient,
    payload: dict,
    sample: RequestSample,
    result: CallResult,
    now_ms,
    on_stream_tokens: Callable[[float, int], None] | None,
) -> None:
    """流式：按事件计时（首内容 / 末内容），收 usage 与内容，判定是否走到结束标记。

    传了 ``on_stream_tokens`` 时，实时层随到达增量入账。估算按**请求内累计**字符数
    取整、只发新增量（ASCII 累计 ÷ 4 + 非 ASCII 每字 1，与计费预估
    ``estimate_text_tokens`` 同口径）：逐片独立取整会 `Σ ceil(片/4) ≥ ceil(Σ片/4)`
    只高不低——引擎按 token 出片（英文 3~6 字符）时实时曲线虚高一到三成。累计增量
    发出后 telescoping 求和恒等于合并内容的估算，聚合偏差归零。
    """
    saw_done = False
    error_message: str | None = None
    content_chars = 0
    # 实时层估算的请求内累计：ASCII 总字符、非 ASCII 总字符、已发出的 token 数
    ascii_chars_total = 0
    other_chars_total = 0
    tokens_emitted = 0
    tools = ToolCallAccumulator()
    async with client.stream("POST", CHAT_COMPLETIONS_PATH, json=payload) as response:
        sample.http_status = response.status_code
        sample.gateway_request_id = response.headers.get("x-request-id")
        if response.status_code >= 400:
            sample.error_detail = await _error_detail(response)
            _mark_failed(sample, ERROR_HTTP_STATUS, sample.error_detail)
            return
        content_type = response.headers.get("content-type", "")
        if not content_type.startswith(_EVENT_STREAM_PREFIX):
            body = (await response.aread()).decode("utf-8", errors="replace")
            raise ProtocolShapeError(f"流式响应的 Content-Type 是 {content_type!r}，不是事件流：{body[:120]!r}")

        async for event in iter_chat_stream(response.aiter_lines()):
            if event.is_content:
                stamp = now_ms()
                if sample.first_content_ms is None:
                    sample.first_content_ms = stamp
                sample.last_content_ms = stamp
                text = event.text or ""
                content_chars += len(text)
                if on_stream_tokens is not None:
                    if text.isascii():
                        ascii_chars_total += len(text)
                    else:
                        other_chars_total += len(text)
                    tokens_now = ascii_chars_total // 4 + other_chars_total
                    if tokens_now > tokens_emitted:
                        on_stream_tokens(stamp, tokens_now - tokens_emitted)
                        tokens_emitted = tokens_now
                if event.kind is StreamEventKind.TEXT_DELTA:
                    result.content += event.text or ""
                elif event.kind is StreamEventKind.REASONING_DELTA:
                    result.reasoning += event.text or ""
            elif event.kind is StreamEventKind.TOOL_CALL_START:
                tools.feed(event.tool_index or 0, call_id=event.tool_call_id, name=event.tool_name, arguments=None)
            elif event.kind is StreamEventKind.USAGE:
                result.usage = event.usage
            elif event.kind is StreamEventKind.FINISH:
                result.finish_reason = event.finish_reason
            elif event.kind is StreamEventKind.ERROR:
                error_message = event.message
            elif event.kind is StreamEventKind.DONE:
                saw_done = True
            # 工具参数增量也是内容：在上面 is_content 分支里已计时，这里补聚合
            if event.kind is StreamEventKind.TOOL_ARGS_DELTA:
                tools.feed(event.tool_index or 0, call_id=None, name=None, arguments=event.text)

    result.tool_calls = tools.finish()
    _settle_stream(
        sample,
        error_message=error_message,
        saw_done=saw_done,
        usage=result.usage,
        content_chars=content_chars,
        # 估算输入长度只在「上游没报 usage」时要用；agent 模式的 payload 带着整段会话
        # 历史，每请求无条件重估会随轮次白白放大开销
        input_estimate=lambda: _estimate_input_tokens(payload),
    )


async def _execute_json(client: httpx.AsyncClient, payload: dict, sample: RequestSample, result: CallResult) -> None:
    """非流式：解析 JSON 响应。没有内容到达时刻，所以没有 TTFT 与生成速度。"""
    response = await client.post(CHAT_COMPLETIONS_PATH, json=payload)
    sample.http_status = response.status_code
    sample.gateway_request_id = response.headers.get("x-request-id")
    if response.status_code >= 400:
        sample.error_detail = await _error_detail(response)
        _mark_failed(sample, ERROR_HTTP_STATUS, sample.error_detail)
        return
    try:
        body = response.json()
    except ValueError as e:
        # 200 但响应体不是 JSON（网关/上游回了 HTML 错误页等）。不转成协议错误的话它会
        # 逃出本函数的全部处理器：样本停在默认的「成功」，异常还会一路把整个 run 判成
        # 执行器错误——这是上游的问题，不是执行器的缺陷
        raise ProtocolShapeError(f"非流式响应不是合法 JSON: {e}") from e
    parsed = parse_chat_completion(body)
    result.content = parsed.content
    result.reasoning = parsed.reasoning
    result.tool_calls = list(parsed.tool_calls)
    result.finish_reason = parsed.finish_reason
    result.usage = parsed.usage
    if parsed.usage is not None:
        _apply_protocol_usage(sample, parsed.usage)
    else:
        # 非流式没有内容到达时刻，无法按到达节奏估输出；输入按请求体估、输出按回答长度估
        output_estimate = estimate_text_tokens(parsed.content + parsed.reasoning + parsed.tool_arguments)
        _apply_estimated_usage(sample, _estimate_input_tokens(payload), output_estimate)


def _settle_stream(
    sample: RequestSample,
    *,
    error_message: str | None,
    saw_done: bool,
    usage: dict | None,
    content_chars: int,
    input_estimate: Callable[[], int],
) -> None:
    """流结束后的判定：先看有没有走完，再看用量。

    ``input_estimate`` 是惰性求值的估算入口——只有落到「上游没报 usage 且已收到内容」
    这一支才真正去算，避免正常带 usage 的路径白扫一遍请求体。
    """
    if error_message is not None:
        _mark_failed(sample, ERROR_PROTOCOL, f"上游在流中报错：{error_message}")
        return
    if not saw_done:
        # 行流枯竭也没见到 [DONE]：上游半途断开。已收到的内容不丢（计时仍在样本上），
        # 但这次响应不完整，不能记成功
        _mark_failed(sample, ERROR_PROTOCOL, "流式响应在结束标记前中断")
        return
    if usage is not None:
        _apply_protocol_usage(sample, usage)
    elif content_chars > 0:
        _apply_estimated_usage(sample, input_estimate(), estimate_text_tokens("x" * content_chars))
    else:
        # 走完了但既没有 usage 也没有任何内容：没有任何依据可估，记缺失
        sample.usage_source = "missing"


def _apply_protocol_usage(sample: RequestSample, usage: dict) -> None:
    prompt, completion, _total = usage_totals(usage)
    sample.input_tokens = prompt
    sample.output_tokens = completion
    sample.cached_tokens = extract_cached_tokens(usage)
    sample.usage_source = "protocol"


def _apply_estimated_usage(sample: RequestSample, input_estimate: int, output_estimate: int) -> None:
    sample.input_tokens = input_estimate
    sample.output_tokens = output_estimate
    sample.usage_source = "estimated"


def _estimate_input_tokens(payload: dict) -> int:
    """请求体里消息内容的估算 token 数（与网关计费预估同口径）。"""
    total = 0
    for message in payload.get("messages") or []:
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                total += estimate_text_tokens(content)
    return total


def _mark_failed(sample: RequestSample, error_kind: str, detail: str) -> None:
    sample.status = "failed"
    sample.error_kind = error_kind
    sample.error_detail = detail


async def _error_detail(response: httpx.Response) -> str:
    """非 2xx 响应的摘要：``HTTP <状态> <code>: <message>``，取不到错误体时退回状态短句。

    网关的错误体是 ``{"error": {"code", "message", "type"}}``。``code`` 能把失败归因到
    具体机制——``upstream_timeout`` 是网关自己的首字节墙钟，``no_available_endpoint``
    是端点熔断或没有候选——所以把它原样放进摘要。
    """
    status = response.status_code
    try:
        body = await response.aread()
        dumped = json.loads(body)
    except Exception:
        return f"HTTP {status}"
    error = dumped.get("error") if isinstance(dumped, dict) else None
    if not isinstance(error, dict):
        return f"HTTP {status} {body[:120]!r}"
    code = error.get("code")
    message = error.get("message")
    parts = [str(part) for part in (code, message) if part]
    if not parts:
        return f"HTTP {status}"
    return f"HTTP {status} " + ": ".join(parts)


__all__ = [
    "ERROR_HTTP_STATUS",
    "ERROR_TIMEOUT",
    "ERROR_CONNECT",
    "ERROR_PROTOCOL",
    "RequestSpec",
    "execute_request",
]
