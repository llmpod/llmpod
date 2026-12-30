"""崩溃日志清洗单测（纯函数）：ANSI 去色、``\\r`` 进度条折叠、尾部/traceback 取段、长度预算。

钉的是「落库前把不可用的原始输出洗成可用摘要」这四件事——引擎 stdout 直接入库的三个毛病
（进度条刷屏、色码噪声、体量无上限）各对应一组断言。
"""

from __future__ import annotations

from llmpod.apps.manager.deployment import crashlog
from llmpod.apps.manager.deployment.crashlog import clean_log_lines, extract_traceback, summarize_crash_log


class TestCleanLogLines:
    def test_strips_ansi(self):
        assert clean_log_lines("\x1b[2;36m  INFO\x1b[0;0m booting") == ["  INFO booting"]

    def test_collapses_carriage_return_to_last_segment(self):
        """tqdm 用 \\r 覆写同一行：终端看到的是末段，摘要也取末段（否则一条进度占几十行）。"""
        raw = "Loading weights:  10%|█\rLoading weights:  90%|███\n"
        assert clean_log_lines(raw) == ["Loading weights:  90%|███"]

    def test_drops_blank_and_whitespace_only_lines(self):
        assert clean_log_lines("a\n   \n\nb\r\n") == ["a", "b"]

    def test_clips_oversized_line(self):
        line = "x" * (crashlog.LINE_MAX_CHARS + 500)
        out = clean_log_lines(line)
        assert len(out) == 1
        assert len(out[0]) == crashlog.LINE_MAX_CHARS  # 省略号占掉一个字符位，总长仍不超上限
        assert out[0].endswith("…")

    def test_empty_input(self):
        assert clean_log_lines("") == []
        assert clean_log_lines(None) == []


class TestExtractTraceback:
    def test_first_block_only(self):
        """只取第一段：崩溃后引擎常连打重复栈，第一份才是死因。"""
        lines = ["INFO start", "Traceback (most recent call last):", "  File a.py", "ValueError: boom"]
        block, n = extract_traceback(lines)
        assert block.startswith("Traceback") and "ValueError: boom" in block
        assert n == 3

    def test_no_traceback(self):
        assert extract_traceback(["CUDA out of memory"]) is None


class TestNoiseFilter:
    """平台自造的探活噪声要滤掉——它会把真因挤出尾部预算（实测占 193 行里的 127 行）。"""

    def test_drops_successful_probe_access_lines(self):
        raw = (
            'INFO 10.0.0.1:1 - "GET /metrics HTTP/1.1" 200 OK\n'
            'INFO 10.0.0.1:2 - "GET /health HTTP/1.1" 200 OK\n'
            "ValueError: 真因\n"
        )
        assert clean_log_lines(raw) == ["ValueError: 真因"]

    def test_anchored_to_http_version_not_bare_substring(self):
        """只认标准访问日志形态（带 HTTP/x.y 与状态码），正文里偶然出现路径不误删。"""
        keep = "cuda error at /health endpoint handling, see GET /health HTTP/0.9 fallback"
        assert clean_log_lines(keep) == [keep]

    def test_keeps_failed_probe_lines(self):
        """/health 返回非 2xx 恰是故障线索（引擎半死），不能当噪声丢掉。"""
        line = 'INFO 10.0.0.1:1 - "GET /health HTTP/1.1" 503 Service Unavailable'
        assert clean_log_lines(line) == [line]

    def test_keeps_business_traffic(self):
        """/v1/chat/completions 等真实请求日志不在噪声名单内。"""
        line = 'INFO 10.0.0.1:9 - "POST /v1/chat/completions HTTP/1.1" 200 OK'
        assert clean_log_lines(line) == [line]

    def test_summary_reports_noise_as_missing_lines(self):
        """噪声被丢弃后 lines 计的是保留量：调用方据此知道尾部还有多少有效信息。"""
        raw = "\n".join('x - "GET /metrics HTTP/1.1" 200 OK' for _ in range(5)) + "\nboom\n"
        digest = summarize_crash_log(raw)
        assert digest.lines == 1 and digest.tail == "boom"


class TestSummarizeCrashLog:
    def test_plain_error_log(self):
        raw = "INFO boot\nTraceback (most recent call last):\n  File v.py\nValidationError: bad path\n"
        tail, tb, lines, truncated = summarize_crash_log(raw)
        assert "ValidationError: bad path" in tail
        assert tb and tb.startswith("Traceback")
        assert lines == 4 and truncated is False

    def test_nothing_usable_returns_none(self):
        """容器刚建就死、日志未落盘 → 不给空摘要（调用方据此不下发）。"""
        assert summarize_crash_log("") is None
        assert summarize_crash_log("\n\r\x1b[0m") is None

    def test_tail_keeps_recent_lines_and_flags_truncation(self):
        raw = "\n".join(f"line{i}" for i in range(crashlog.TAIL_LINES + 50))
        tail, _, lines, truncated = summarize_crash_log(raw)
        assert lines == crashlog.TAIL_LINES + 50
        assert truncated is True
        kept = tail.splitlines()
        assert len(kept) == crashlog.TAIL_LINES
        assert kept[0] == "line50" and kept[-1] == f"line{lines - 1}"  # 丢的是头部，保住靠近崩溃点的尾段

    def test_char_budget_clips_from_head(self):
        """行数没超但字符超预算（每行都是长文本）：同样掐头留尾并标记。

        每行带可辨序号——若只断言长度，「保头」与「保尾」两种实现都能过（同质行内容
        无法区分方向），变异测不出。
        """
        fat = [f"{i}:" + ("E" * (crashlog.LINE_MAX_CHARS - 4)) for i in range(40)]
        tail, _, lines, truncated = summarize_crash_log("\n".join(fat))
        assert lines == 40
        assert truncated is True
        assert len(tail) <= crashlog.TAIL_MAX_CHARS
        kept = tail.splitlines()
        assert kept[-1] == fat[-1]  # 靠近崩溃点的末行必须在
        assert fat[0] not in tail  # 最早的行必须被丢弃
        assert kept == sorted(kept, key=lambda s: int(s.split(":")[0]))  # 保留段顺序不变（非反转）

    def test_long_traceback_flags_truncation(self):
        lines = ["Traceback (most recent call last):"] + [
            f"  File f{i}.py" for i in range(crashlog.TRACEBACK_MAX_LINES + 20)
        ]
        _, tb, _, truncated = summarize_crash_log("\n".join(lines))
        assert truncated is True
        assert len(tb.splitlines()) == crashlog.TRACEBACK_MAX_LINES
