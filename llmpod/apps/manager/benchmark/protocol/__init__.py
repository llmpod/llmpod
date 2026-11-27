"""基准测试的协议适配：把模型响应解析成归一化事件（当前只有 openai 协议）。

与网关转发层的职责不同：网关是「整形后原样透传」，这里是「构造请求并消费响应以
计时」。两者不共用转发代码，但 usage 抽取复用网关的同一份纯函数，避免口径漂移。

适配器分两个能力：

- 请求构造：messages / stream / max_tokens / tools / tool_choice / reasoning_effort；
- 响应消费：把 SSE 流或 JSON 响应解析成 :class:`StreamEvent` 序列，供驱动判定
  「首内容 / 末内容」时刻与采集 usage；流式的工具调用分片用 :class:`ToolCallAccumulator`
  聚合成完整的 :class:`ToolCall`。
"""

from llmpod.apps.manager.benchmark.protocol.openai import (
    CHAT_COMPLETIONS_PATH,
    ChatCompletionResult,
    ProtocolShapeError,
    StreamEvent,
    StreamEventKind,
    ToolCall,
    ToolCallAccumulator,
    build_chat_payload,
    iter_chat_stream,
    parse_chat_completion,
)

__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "ChatCompletionResult",
    "ProtocolShapeError",
    "StreamEvent",
    "StreamEventKind",
    "ToolCall",
    "ToolCallAccumulator",
    "build_chat_payload",
    "iter_chat_stream",
    "parse_chat_completion",
]
