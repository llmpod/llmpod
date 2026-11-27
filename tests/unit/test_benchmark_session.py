"""Coding Agent 会话执行：请求次数 / 工具往返 / 历史增长 / 终止条件 / 前缀策略。

用假的发送函数（不发 HTTP），验证会话内的 ReAct 循环逻辑。
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from llmpod.apps.manager.benchmark import session as ses
from llmpod.apps.manager.benchmark.contract import AgentConfig, CallResult, RequestSample
from llmpod.apps.manager.benchmark.loadgen import LoadGenerator, estimate_text_tokens
from llmpod.apps.manager.benchmark.stats import CANCELLED, FAILED, SUCCEEDED, RunCollector


def _clock():
    origin = time.monotonic()
    return lambda: (time.monotonic() - origin) * 1000.0


def _plan(**overrides) -> ses.SessionPlan:
    fields = dict(
        session_index=0,
        config=AgentConfig(),
        max_output_tokens=64,
        stream=True,
        reasoning_effort=None,
        context_limit=None,
        uid_prefix="",
    )
    fields.update(overrides)
    return ses.SessionPlan(**fields)


class FakeSend:
    """假的发送函数：按 tool_choice 决定回什么，记下每次收到的消息与参数。"""

    def __init__(self, *, tool_calls: int = 1, fail_at: set[tuple[int, int]] | None = None, mode: str = "ok") -> None:
        self.tool_calls_per_call = tool_calls
        self.fail_at = fail_at or set()  # (turn, call) → 这次调用 HTTP 失败
        self.mode = mode  # ok | no_tools | bad_json | truncated | text_tool_call
        self.seen: list[dict] = []  # 每次调用的 {messages, tool_choice, n_messages}

    async def __call__(self, messages, tool_choice, sample: RequestSample, result: CallResult) -> None:
        self.seen.append({"messages": [dict(m) for m in messages], "tool_choice": tool_choice, "n": len(messages)})
        sample.dispatch_ms = 0.0
        sample.end_ms = 10.0
        key = (sample.turn_index, sample.call_index)
        if key in self.fail_at:
            sample.status = FAILED
            sample.error_kind = "http_status"
            sample.http_status = 500
            return
        sample.status = SUCCEEDED
        sample.first_content_ms = 1.0
        sample.last_content_ms = 9.0
        sample.input_tokens = 100 + len(messages)
        sample.output_tokens = 20
        sample.usage_source = "protocol"
        sample.finish_reason = "tool_calls" if isinstance(tool_choice, dict) else "stop"
        if isinstance(tool_choice, dict):  # 强制工具
            if self.mode == "truncated":
                sample.finish_reason = "length"
                result.finish_reason = "length"
                result.tool_calls.append(
                    type(
                        "T",
                        (),
                        {"id": "call-trunc", "name": ses.TOOL_NAME, "arguments": '{"query": "为什么no bread flat we am'},
                    )()
                )
                return
            if self.mode == "no_tools":
                result.content = "我不需要工具"
                return
            if self.mode == "bad_json":
                args = "{not json"
            else:
                args = json.dumps({"query": f"t{sample.turn_index}c{sample.call_index}"})
            for i in range(self.tool_calls_per_call):
                result.tool_calls.append(
                    type(
                        "T",
                        (),
                        {
                            "id": f"call-{sample.turn_index}-{sample.call_index}-{i}",
                            "name": ses.TOOL_NAME,
                            "arguments": args,
                        },
                    )()
                )
        else:  # 最终回答
            result.content = (
                "最终回答" if self.mode != "text_tool_call" else '<tool_call>\n{"name": "search_files"}\n</tool_call>'
            )


def _collector() -> RunCollector:
    return RunCollector(window_ms=10_000)


def _sample_factory() -> RequestSample:
    return RequestSample(request_uid="")


class RecordingCollector(RunCollector):
    """记下每条登记进来的样本（汇总只有计数，拿不到逐条）。"""

    def __init__(self) -> None:
        super().__init__(window_ms=10_000)
        self.recorded: list[RequestSample] = []

    def record(self, sample: RequestSample) -> None:
        self.recorded.append(sample)
        super().record(sample)


async def _run(plan: ses.SessionPlan, send: FakeSend):
    collector = _collector()
    outcome = await ses.run_session(
        plan,
        generator=LoadGenerator(seed=1, input_tokens=64),
        send=send,
        collector=collector,
        now_ms=_clock(),
        sample_factory=_sample_factory,
    )
    return outcome, collector


class TestCallCounts:
    """计划请求数与工具执行数的验收口径。

    默认配置下（5 轮、每轮 2 次工具往返）无失败时共 150 次请求、100 次工具执行；
    关闭工具后每轮只剩 1 次最终回答，共 50 次请求。
    """

    async def test_single_session_default_makes_15_calls_and_10_tool_executions(self):
        outcome, collector = await _run(_plan(), FakeSend())
        # 5 轮 × (2 次工具往返 + 1 次最终回答)
        assert outcome.calls == 15
        assert outcome.tool_executions == 10
        assert outcome.terminated_early is False
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.requests == 15
        assert summary.succeeded == 15
        assert summary.failed == 0

    async def test_ten_sessions_make_150_calls_and_100_tool_executions(self):
        """10 个会话各自独立：总请求数 = 会话 × 轮 × (往返 + 1)，工具执行 = 会话 × 轮 × 往返。"""
        collector = _collector()
        total_calls = 0
        total_tools = 0
        for session_index in range(10):
            outcome = await ses.run_session(
                _plan(session_index=session_index),
                generator=LoadGenerator(seed=1, input_tokens=64),
                send=FakeSend(),
                collector=collector,
                now_ms=_clock(),
                sample_factory=_sample_factory,
            )
            total_calls += outcome.calls
            total_tools += outcome.tool_executions
        assert total_calls == 150
        assert total_tools == 100
        assert collector.summary(elapsed_ms=1000, inflight=0).requests == 150

    async def test_tools_disabled_makes_50_calls_no_tools(self):
        """关工具：每轮只有最终回答，10 会话 × 5 轮 = 50 次请求，0 次工具执行。"""
        config = AgentConfig(tools={"enabled": False})
        send = FakeSend()
        outcome, _ = await _run(_plan(config=config), send)
        assert outcome.calls == 5  # 单会话
        assert outcome.tool_executions == 0
        # 工具定义照发（上下文预算的固定开销按它计入），但调用必须明确禁止：
        # 不发 "none" 的话官方默认是 "auto"，模型可以自行发起工具调用
        assert all(s["tool_choice"] == "none" for s in send.seen)

    async def test_round_trips_change_counts_linearly(self):
        config = AgentConfig(tools={"round_trips": 4})
        outcome, _ = await _run(_plan(config=config), FakeSend())
        assert outcome.calls == 5 * 5
        assert outcome.tool_executions == 5 * 4

    async def test_concurrency_does_not_change_per_session_counts(self):
        """并发会话数是调度器的事：单个会话的请求数与它无关。"""
        for concurrency in (1, 5, 128):
            config = AgentConfig(sessions=128, concurrency=concurrency)
            outcome, _ = await _run(_plan(config=config), FakeSend())
            assert (outcome.calls, outcome.tool_executions) == (15, 10)


class TestMessageHistory:
    async def test_history_grows_each_turn(self):
        send = FakeSend()
        await _run(_plan(), send)
        # 每次调用看到的消息数单调不减，且逐轮增长
        sizes = [s["n"] for s in send.seen]
        assert sizes == sorted(sizes)
        # 第 1 轮第 1 次：system + user = 2；第 1 轮第 2 次：+ assistant(tool_calls) + tool = 4；
        # 第 1 轮最终回答：6；第 2 轮第 1 次：+ assistant(回答) + user = 8
        assert sizes[:4] == [2, 4, 6, 8]
        # 每轮净增 6 条（2 组工具往返各 2 条 + 最终回答 + 下一轮 user）。
        # 第 5 轮最后一次调用前 = 2 + 4 轮 × 6 + 本轮 2 组往返 4 条 = 30
        assert sizes[-1] == 2 + 4 * 6 + 4 == 30
        # 每轮三次调用的消息数构成等差
        assert sizes[12:15] == [26, 28, 30]

    async def test_tool_results_are_appended_with_matching_ids(self):
        send = FakeSend()
        await _run(_plan(), send)
        second_call = send.seen[1]["messages"]
        assert second_call[2]["role"] == "assistant"
        assert second_call[2]["tool_calls"][0]["function"]["name"] == ses.TOOL_NAME
        assert second_call[3]["role"] == "tool"
        assert second_call[3]["tool_call_id"] == second_call[2]["tool_calls"][0]["id"]
        assert second_call[3]["content"]  # 工具结果非空

    async def test_two_parallel_tool_calls_each_get_a_result(self):
        """模型一次返回两个工具调用：各自执行、各回填一条 tool 消息，id 一一对应。"""
        send = FakeSend(tool_calls=2)
        outcome, _ = await _run(_plan(), send)
        assert outcome.tool_executions == 10 * 2
        second_call = send.seen[1]["messages"]
        assistant = second_call[2]
        tool_messages = second_call[3:5]
        assert assistant["role"] == "assistant"
        assert [m["role"] for m in tool_messages] == ["tool", "tool"]
        assert [m["tool_call_id"] for m in tool_messages] == [c["id"] for c in assistant["tool_calls"]]
        assert all(m["content"] for m in tool_messages)
        assert len(second_call) == 5

    async def test_final_answer_is_appended_as_assistant_text(self):
        send = FakeSend()
        await _run(_plan(config=AgentConfig(turns=2)), send)
        second_turn_first = send.seen[3]["messages"]
        assert second_turn_first[-2] == {"role": "assistant", "content": "最终回答"}
        assert second_turn_first[-1]["role"] == "user"

    async def test_system_prompt_is_first_and_stable(self):
        send = FakeSend()
        await _run(_plan(), send)
        for s in send.seen:
            assert s["messages"][0] == {"role": "system", "content": ses.SYSTEM_PROMPT}


class TestToolChoice:
    async def test_tool_calls_are_forced_then_disabled(self):
        send = FakeSend()
        await _run(_plan(), send)
        choices = [s["tool_choice"] for s in send.seen]
        # 每轮：强制、强制、none
        assert choices[:3] == [ses.FORCE_TOOL_CHOICE, ses.FORCE_TOOL_CHOICE, "none"]
        assert all(c == "none" for c in choices[2::3])


class TestSamples:
    async def test_samples_carry_session_turn_call_coordinates(self):
        send = FakeSend()
        collector = RecordingCollector()
        await ses.run_session(
            _plan(session_index=7),
            generator=LoadGenerator(seed=1, input_tokens=64),
            send=send,
            collector=collector,
            now_ms=_clock(),
            sample_factory=_sample_factory,
        )
        recorded = collector.recorded
        assert len(recorded) == 15
        assert {s.session_index for s in recorded} == {7}
        assert [(s.turn_index, s.call_index, s.is_tool_call) for s in recorded[:3]] == [
            (0, 0, True),
            (0, 1, True),
            (0, 2, False),
        ]
        assert len({s.request_uid for s in recorded}) == 15
        assert all(s.end_ms is not None for s in recorded)


class TestTermination:
    async def test_http_failure_stops_the_session_without_catching_up(self):
        """第 2 轮第 1 次失败：会话终止，后续轮次不再发请求（不补发追齐计划数）。"""
        send = FakeSend(fail_at={(1, 0)})
        outcome, collector = await _run(_plan(), send)
        assert outcome.terminated_early is True
        assert outcome.calls == 4  # 第 1 轮 3 次 + 第 2 轮失败的 1 次
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.succeeded == 3
        assert summary.failed == 1
        assert summary.failures[0].error_kind == "http_status"
        # 之前已完成的调用照常保留
        assert summary.requests == 4

    async def test_model_ignoring_forced_tool_is_tool_protocol_failure(self):
        """强制工具但模型没给工具调用：该调用记 tool_protocol 失败（不能算成功），会话终止。"""
        send = FakeSend(mode="no_tools")
        outcome, collector = await _run(_plan(), send)
        assert outcome.terminated_early is True
        assert outcome.calls == 1
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.succeeded == 0
        assert summary.failed == 1
        assert summary.failures[0].error_kind == "tool_protocol"
        assert "没有按 tool_choice" in summary.failures[0].last_detail

    async def test_tool_arguments_not_json_is_tool_protocol_failure(self):
        send = FakeSend(mode="bad_json")
        outcome, collector = await _run(_plan(), send)
        assert outcome.terminated_early is True
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.succeeded == 0, "工具参数不合法的调用不能被算成成功"
        assert summary.failures[0].error_kind == "tool_protocol"

    async def test_truncated_tool_arguments_are_reported_as_truncation_not_bad_format(self):
        """参数没写完、且响应被输出上限截断（finish_reason=length）：记 tool_truncated。

        真机上见过：小模型把输入逐词抄进参数，写到上限被掐断。两类失败混在一起时看报告的
        人会以为请求格式写错了，实际只需要调大输出上限。
        """
        send = FakeSend(mode="truncated")
        outcome, collector = await _run(_plan(), send)
        assert outcome.terminated_early is True
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.failed == 1
        assert summary.failures[0].error_kind == "tool_truncated"
        assert "被上限截断" in summary.failures[0].last_detail

    async def test_tool_call_as_text_in_final_answer_is_not_a_failure(self):
        """真机上见过：tool_choice=none 时小模型把工具调用当文本吐出。协议上这是合法的
        最终回答，如实记成功，会话继续。"""
        send = FakeSend(mode="text_tool_call")
        outcome, collector = await _run(_plan(), send)
        assert outcome.terminated_early is False
        assert outcome.calls == 15
        assert collector.summary(elapsed_ms=1000, inflight=0).succeeded == 15

    async def test_cancellation_is_recorded_as_cancelled(self):
        """用户停止：在途调用记「已取消」，登记后取消向上传播。"""

        async def cancelling_send(messages, tool_choice, sample, result):
            sample.status = CANCELLED
            raise asyncio.CancelledError()

        collector = RecordingCollector()
        with pytest.raises(asyncio.CancelledError):
            await ses.run_session(
                _plan(),
                generator=LoadGenerator(seed=1, input_tokens=64),
                send=cancelling_send,
                collector=collector,
                now_ms=_clock(),
                sample_factory=_sample_factory,
            )
        recorded = collector.recorded
        assert len(recorded) == 1 and recorded[0].status == CANCELLED
        summary = collector.summary(elapsed_ms=100, inflight=0)
        assert summary.cancelled == 1 and summary.failed == 0
        assert summary.active_conversations_peak == 1


class TestContextLimit:
    async def test_tight_limit_stops_early_with_context_limit_kind(self):
        """上下文上限设得很紧：历史增长到装不下时，下一次调用不派发，记 context_limit。

        上限 600：第 1 次调用（固定开销 + system + user + 输出上限）放得下；两次工具往返
        各追加 assistant + tool 两条消息，第 1 轮还没结束就装不下了。
        """
        send = FakeSend()
        plan = _plan(context_limit=600)
        outcome, collector = await _run(plan, send)
        assert outcome.terminated_early is True
        assert 1 <= outcome.calls < 15
        # 最后那次没有发出去：发送函数没见过它
        assert len(send.seen) == outcome.calls
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.failures[-1].error_kind == "context_limit"
        assert summary.requests == outcome.calls + 1  # 发出去的 + 没发出去的那条失败样本

    async def test_limit_too_small_for_even_the_first_call(self):
        """上限连第 1 次调用都装不下：一条请求都不发，直接记 context_limit。"""
        send = FakeSend()
        plan = _plan(context_limit=100)
        outcome, collector = await _run(plan, send)
        assert outcome.calls == 0
        assert send.seen == []
        summary = collector.summary(elapsed_ms=1000, inflight=0)
        assert summary.requests == 1
        assert summary.failures[0].error_kind == "context_limit"

    async def test_budget_counts_the_fixed_overhead(self):
        """预算里含工具定义与聊天模板的固定开销：上限刚好等于「固定开销 + 首次调用」时放行，
        再少 1 个 token 就拦——差出来的正是固定开销。"""
        generator = LoadGenerator(seed=1, input_tokens=64)
        system = estimate_text_tokens(ses.SYSTEM_PROMPT) + ses.MESSAGE_OVERHEAD_TOKENS
        user = estimate_text_tokens(generator.turn_input(0, 0)) + ses.MESSAGE_OVERHEAD_TOKENS
        just_enough = ses.FIXED_PROMPT_OVERHEAD_TOKENS + system + user + 64

        send = FakeSend()
        outcome, _ = await _run(_plan(context_limit=just_enough), send)
        assert outcome.calls >= 1

        send = FakeSend()
        outcome, _ = await _run(_plan(context_limit=just_enough - 1), send)
        assert outcome.calls == 0
        assert send.seen == []

    async def test_generous_limit_never_triggers(self):
        send = FakeSend()
        plan = _plan(context_limit=1_000_000)
        outcome, collector = await _run(plan, send)
        assert outcome.terminated_early is False
        assert collector.summary(elapsed_ms=1000, inflight=0).failed == 0

    async def test_no_limit_never_checks_budget(self):
        send = FakeSend()
        outcome, collector = await _run(_plan(context_limit=None), send)
        assert outcome.calls == 15
        assert collector.summary(elapsed_ms=1000, inflight=0).failed == 0


class TestPrefixStrategy:
    async def test_reuse_keeps_user_inputs_clean(self):
        send = FakeSend()
        await _run(_plan(config=AgentConfig(prefix_cache="reuse")), send)
        first_user = send.seen[0]["messages"][1]["content"]
        assert first_user.startswith("Session 0 turn 0")

    async def test_vary_puts_session_noise_at_the_very_front_of_first_message(self):
        """vary：第一条非垫场消息（第一轮 user 输入）就必须各会话不同——网关亲和按
        逐消息算边界哈希，首边界相同会把同会话各轮吸到同一端点。"""
        firsts = set()
        for session_index in range(20):
            send = FakeSend()
            await _run(_plan(session_index=session_index, config=AgentConfig(prefix_cache="vary", turns=1)), send)
            firsts.add(send.seen[0]["messages"][1]["content"])
        assert len(firsts) == 20
        # 噪声在最前面
        send = FakeSend()
        await _run(_plan(session_index=3, config=AgentConfig(prefix_cache="vary")), send)
        assert send.seen[0]["messages"][1]["content"].startswith("Ref 3.")

    async def test_vary_noise_is_equal_length_across_sessions(self):
        lengths = set()
        for session_index in range(20):
            send = FakeSend()
            await _run(_plan(session_index=session_index, config=AgentConfig(prefix_cache="vary", turns=1)), send)
            lengths.add(len(send.seen[0]["messages"][1]["content"]))
        assert len(lengths) <= 3  # 表头里的会话序号位数不同，长度只差几个字符

    async def test_same_session_same_turn_is_deterministic(self):
        texts = []
        for _ in range(2):
            send = FakeSend()
            await _run(_plan(session_index=5), send)
            texts.append(send.seen[0]["messages"][1]["content"])
        assert texts[0] == texts[1]
