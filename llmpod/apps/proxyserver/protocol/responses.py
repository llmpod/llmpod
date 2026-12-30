"""OpenAI Responses API（/v1/responses）适配器（原生直通，不翻译）。

转发走 httpx 裸调用（宽松解析，容忍引擎兼容层的未知/缺失字段），官方 openai SDK
不实例化客户端、不承担网络层。响应全量透传，仅 model 回写别名（别名契约：客户端
看到的 model 必须是其请求过的别名，漏出 served_model 会断回填链路）。

与 chat 面的关键差异（实测 vLLM 0.34 / SGLang 0.5.17 源码核实）：

- SSE 事件流是 ``event:``+``data:`` 双行帧，**没有 [DONE] 尾哨兵**——流终止即
  收尾，正常终止的标志是收到终态事件（见 ``_TERMINAL_EVENTS``）；
- usage 在终态事件的 ``response.usage`` 里整包出现（含 input/output/cached/
  reasoning 细分），中途事件不带 usage；``response.usage.input_tokens`` 已含
  cached 部分，归一只做字段改名（prompt/completion/total），**不做求和**——
  anthropic 的求和口径（input 不含 cache 读取）在这里会把 cached 双计；
- model 在事件 ``response`` 对象内（顶层无 model 字段），回写须覆盖所有携带
  response 对象的事件帧；``response.output_item.added`` 等 item 事件不含 model。
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

from llmpod.apps.proxyserver.protocol.base import (
    ForwardResult,
    ProtocolAdapter,
    StreamEvent,
    UploadPart,
    bearer_headers,
    eager_stream,
    face_url,
    is_error_payload,
    json_payload,
    parse_error_event,
    raise_for_payload_error,
)
from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.apps.proxyserver.encoding import lenient_utf8, parse_wire_json
from llmpod.core.engine_http import post_engine, raise_for_engine_status

# EOF 未见终态由 inference_handler 标记为中断。兼容 SGLang 的 response.done。
_TERMINAL_EVENTS = frozenset({"response.completed", "response.incomplete", "response.done"})


def _terminal_finish_reason(dumped: dict) -> str | None:
    """终态事件 → 结束原因（原样保留不归一，查询侧统一翻译截断口径）。

    completed → stop；incomplete（``incomplete_details.reason``）→ 保留原值
    （``max_output_tokens`` = 被输出上限截断）。
    """
    etype = dumped.get("type")
    if etype in ("response.completed", "response.done"):
        return "stop"
    if etype == "response.incomplete":
        details = dumped.get("response") or {}
        reason = (details.get("incomplete_details") or {}).get("reason") if isinstance(details, dict) else None
        return str(reason) if reason else "incomplete"
    return None


def _usage_of(response: Any) -> dict | None:
    """从 response 对象提取 usage（事件帧的 ``response`` 或非流式顶层）；非对象返回 None。

    归一：input_tokens→prompt_tokens、output_tokens→completion_tokens、
    total_tokens 缺失按两者之和补——**不做任何求和覆盖**（input_tokens 已含
    cached，sum 会双计）；cached/reasoning 细分字段原样保留（落账侧
    extract_cached_tokens / reasoning 提取各自读取）。非终态事件的 usage=None
    （vLLM/SGLang 均只在终态帧带 usage，宽容兼容任一帧带值）。
    """
    if not isinstance(response, dict):
        return None
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None
    result = dict(usage)
    if "input_tokens" in usage:
        result["prompt_tokens"] = usage["input_tokens"]
    if "output_tokens" in usage:
        result["completion_tokens"] = usage["output_tokens"]
    if "total_tokens" not in usage:
        result["total_tokens"] = result.get("prompt_tokens", 0) + result.get("completion_tokens", 0)
    return result


def _delta_text(dumped: dict) -> str | None:
    """增量文本事件 → 客户端可见文本（output_text / refusal.delta）。"""
    if dumped.get("type") in ("response.output_text.delta", "response.refusal.delta"):
        delta = dumped.get("delta")
        return delta if isinstance(delta, str) else None
    return None


def _delta_billable(dumped: dict) -> str | None:
    """增量非展示文本事件 → 计费用文本（推理/工具参数，断流估算口径）。"""
    etype = dumped.get("type")
    if etype in (
        "response.reasoning_text.delta",
        "response.reasoning_summary_text.delta",
        "response.reasoning_summary.delta",
        "response.function_call_arguments.delta",
        "response.custom_tool_call_input.delta",
    ):
        delta = dumped.get("delta")
        return delta if isinstance(delta, str) else None
    return None


class OpenAIResponsesAdapter(ProtocolAdapter):
    """Responses API 原生直通（不翻译），usage/文本增量在流式逐事件抽出。

    Responses 与 Chat 同属 OpenAI 协议族，使用独立的标准请求路径。
    """

    protocol = "openai"
    # 无 [DONE] 尾哨兵：终态信号是 completed/failed 等终态事件（映射 finish_reason），
    # 干净 EOF 不足以证明正常完成，未见终态事件按中断计
    requires_terminal_event = True

    async def forward(
        self,
        client: httpx.AsyncClient,
        target: RouteTarget,
        *,
        alias_name: str,
        payload: dict,
        passthrough_headers: dict[str, str] | None = None,
        files: list[UploadPart] | None = None,
    ) -> ForwardResult:
        body = dict(payload)
        body["model"] = target.served_model
        # responses 是非主面（与 chat 同属一个 openai 族行，行 path 属于 chat 主面）：
        # 恒走面标准路径，不消费行 path（见 base.face_url）
        url = face_url(target, "/responses")
        headers = bearer_headers(target.api_key)

        if body.get("stream"):
            return await eager_stream(self._stream_responses(client, url, body, headers, alias_name))

        resp = await post_engine(client, url, content=json_payload(body), headers=headers)
        dumped = parse_wire_json(resp.content)
        raise_for_payload_error(dumped)
        shaped: Any = dumped
        usage: dict | None = None
        finish_reason: str | None = None
        if isinstance(dumped, dict):
            shaped = {**dumped, "model": alias_name}
            usage = _usage_of(shaped)
            # 非流式顶层即 response 对象：status/incomplete_details 直接读
            status = shaped.get("status")
            if status == "completed":
                finish_reason = "stop"
            elif status == "incomplete":
                details = shaped.get("incomplete_details") or {}
                finish_reason = str(details.get("reason") or "incomplete")
        # 畸形上游（顶层非对象）：原样透传，不重写 model、不崩溃（usage/finish_reason 维持 None）
        return ForwardResult(body=shaped, usage=usage, finish_reason=finish_reason)

    async def _stream_responses(
        self, client: httpx.AsyncClient, url: str, body: dict, headers: dict, alias_name: str
    ) -> AsyncIterator[StreamEvent]:
        """事件逐条整形：携带 response 对象的事件回写 model；终态事件抽 usage。

        无 [DONE] 尾哨兵——EOF 即流结束（正常与否由终态事件判定，见
        inference_handler 的流式收尾）。
        """
        event_name: str | None = None
        async with client.stream("POST", url, content=json_payload(body), headers=headers) as resp:
            await raise_for_engine_status(resp)
            async for line in resp.aiter_lines():
                line = line.strip()
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data = line[len("data:") :].strip()
                    if data == "[DONE]":
                        # Responses 规范没有 [DONE] 尾哨兵（vLLM/SGLang 都不发），但个别
                        # 第三方兼容网关会照 chat 面习惯补发一帧——吞掉并结束，避免
                        # json.loads 抛错打断已收完终态事件的流（与 openai 面的显式
                        # break 同思路）
                        break
                    if event_name == "error" or (event_name and event_name.endswith(".error")):
                        wire = lenient_utf8(f"event: {event_name}\ndata: {data}\n\n")
                        yield StreamEvent.from_error(wire, parse_error_event(data))
                        return
                    dumped = json.loads(data)
                    if not isinstance(dumped, dict):
                        # 畸形上游（data 非对象）：原样透传，不解析、不崩溃
                        yield StreamEvent(wire=lenient_utf8(f"data: {json.dumps(dumped, ensure_ascii=False)}\n\n"))
                        event_name = None
                        continue
                    etype = dumped.get("type") or event_name
                    if etype:
                        dumped = {**dumped, "type": etype}
                    response_obj = dumped.get("response")
                    if isinstance(response_obj, dict):
                        # model 回写别名：终态/生命周期事件都携带完整 response 快照
                        dumped["response"] = {**response_obj, "model": alias_name}

                    usage = _usage_of(response_obj)
                    finish_reason = _terminal_finish_reason(dumped) if etype in _TERMINAL_EVENTS else None
                    wire = lenient_utf8(
                        f"event: {event_name or (etype or 'event')}\ndata: {json.dumps(dumped, ensure_ascii=False)}\n\n"
                    )
                    # 一些兼容网关只在 response.done 的快照里报告失败。
                    failed_snapshot = is_error_payload(response_obj)
                    if failed_snapshot or etype == "response.failed":
                        detail = response_obj if failed_snapshot and not dumped.get("error") else dumped
                        yield StreamEvent.from_error(
                            wire, detail, fallback="response.failed", usage=usage, finish_reason="error"
                        )
                        return
                    if is_error_payload(dumped) or (etype and etype.endswith(".error")):
                        yield StreamEvent.from_error(wire, dumped, usage=usage)
                        return

                    yield StreamEvent(
                        wire=wire,
                        usage=usage,
                        text=_delta_text(dumped),
                        billable_text=_delta_billable(dumped),
                        finish_reason=finish_reason,
                    )
                    event_name = None


def get_responses_client(api_base: str | None = None, api_key: str | None = None) -> httpx.AsyncClient:
    """共享 responses 连接池（httpx 按 origin 池化，与 openai 面同池）。"""
    return OpenAIResponsesAdapter.get_client(api_base, api_key)
