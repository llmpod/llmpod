"""引擎崩溃日志清洗（纯文本，无 I/O）。

调用方是 manager 的容器销毁点（``reconciler.capture_crash_logs``，紧挨在重建下发之前）：
那里是崩溃容器被销毁前的最后一站——重建走同名替换（node ``_create_or_replace`` 的
409 分支 stop+rm），旧容器的日志文件随 rm 一起消失。放在失败上报入库时采集不可靠，因为
controller 会被 task 事件提前唤醒、先一步把替换发出去。本模块负责把取回的原始输出洗成可
入库的摘要。

原始输出不能直接入库，有三个毛病：

1. **进度条刷屏**：加载权重时 tqdm 用 ``\\r`` 在同一物理行反复覆写，一个 ``\\n`` 行里可能
   塞了几百次进度刷新，直接存会把真正的报错挤出预算；
2. **ANSI 色码**：终端配色以转义序列混在正文里，入库后是 ``\\x1b[2;36m`` 这类噪声；
3. **体量无上限**：多 MB 的崩溃栈直接进 JSONB 会拖慢时间线查询。

故按「先清洗、再挑段、最后限长」处理。读取行数（``RAW_TAIL_LINES``）刻意大于保留行数
（``TAIL_LINES``）：向节点只要 200 行的话，清洗后必然 ≤200 行、``truncated`` 恒 False，
等于把「清洗后挑尾段」退化成「原样照抄尾部」，且崩溃前的真因会被随后的访问日志挤出窗口。

``\\r`` 折叠口径：终端语义下 ``\\r`` 是覆写，取末段即用户真正看到的终态；代价是同一物理行里
先写后被覆的文本会丢——实测仅进度条会这样用，报错与 traceback 都是独立行。
"""

from __future__ import annotations

import re
from typing import NamedTuple

RAW_TAIL_LINES = 1000  # 向节点请求的原始行数（清洗前）
TAIL_LINES = 200  # 清洗后保留的尾部行数
TRACEBACK_MAX_LINES = 80
LINE_MAX_CHARS = 2000  # 单行限长：超长行多是权重清单/JSON dump，掐尾仍可读
TAIL_MAX_CHARS = 16000
TRACEBACK_MAX_CHARS = 8000

# ANSI 转义序列：CSI（颜色/光标控制，vLLM/SGLang 大量使用）+ OSC（窗口标题）
_ANSI_CSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# Python traceback 头：引擎多为 Python，这一段直接给出「哪一行抛的」
_TRACEBACK_HEAD = "Traceback (most recent call last)"
# 平台自造的探活噪声：中央 metrics scraper 周期抓 /metrics、readiness 探活抓 /health，两类
# 访问日志每次同形状，跑得久的引擎里实测占尾部预算六成（193 行里 127 行），把真因挤出窗口。
# **只丢 2xx 成功行**——非 2xx 的 /health 恰是故障线索，必须留着。锚定 HTTP 版本串把误伤
# 压到接近零：正文要逐字含「GET /health HTTP/…」且紧跟 2xx 才会被丢。
# 已知漏网：MindIE 的 readiness 探针走 /v1/models（engine/mindie.py:225），该路径同时是真实
# 业务路由，不加进名单——MindIE 崩溃现场可能被探活行稀释，接受（漏滤是降级，误杀才是事故）。
_ACCESS_NOISE = re.compile(r'"GET /(?:metrics|health) HTTP/[^"]*" 2\d\d')


class CrashLog(NamedTuple):
    """清洗结果，``as_extra()`` 即 deploy_log.extra.engine_log 的形状。

    计数口径都针对**清洗后**的行：噪声过滤掉的探活行不计入，所以 ``lines`` 不是原始行数，
    读的人据此判断「有效内容还剩多少」，而非「引擎总共打了多少行」。
    """

    tail: str
    traceback: str | None
    lines: int  # 清洗后有效行数（tail 只是尾部，lines>TAIL_LINES 即知被截）
    truncated: bool  # 行数或字符任一超预算

    def as_extra(self) -> dict:
        return {
            "tail": self.tail,
            "traceback": self.traceback,
            "lines": self.lines,
            "truncated": self.truncated,
        }


def clean_log_lines(raw: str | None) -> list[str]:
    """引擎原始输出 → 清洗后的逻辑行列表。

    四步：去 ANSI、折叠 ``\\r`` 覆写、滤掉平台自造的 2xx 探活噪声、逐行限长。
    """
    if not raw:
        return []
    text = _ANSI_CSI.sub("", raw)
    text = _ANSI_OSC.sub("", text)
    lines: list[str] = []
    for physical in text.split("\n"):
        segments = [seg for seg in physical.split("\r") if seg.strip()]
        if not segments:
            continue
        line = segments[-1].rstrip()
        if not line or _ACCESS_NOISE.search(line):
            continue
        if len(line) > LINE_MAX_CHARS:
            line = line[: LINE_MAX_CHARS - 1] + "…"  # 留 1 字给省略号，总长仍 ≤ 上限
        lines.append(line)
    return lines


def _clip(lines: list[str], max_chars: int) -> tuple[str, bool]:
    """行列表 → 文本；超字符预算时从**头部**丢弃（保住靠近崩溃点的尾段）。"""
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined, False
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) + 1 > max_chars:
            break
        kept.append(line)
        used += len(line) + 1
    kept.reverse()
    return "\n".join(kept), True


def extract_traceback(lines: list[str]) -> tuple[str, int] | None:
    """首个 Python traceback 段（含头部行，最多 ``TRACEBACK_MAX_LINES`` 行）。

    只取**第一段**：崩溃后引擎常连打多份重复栈，第一份才是死因，后续是噪声。
    """
    for i, line in enumerate(lines):
        if _TRACEBACK_HEAD in line:
            block = lines[i : i + TRACEBACK_MAX_LINES]
            return "\n".join(block)[:TRACEBACK_MAX_CHARS], len(block)
    return None


def summarize_crash_log(raw: str | None) -> CrashLog | None:
    """引擎原始输出 → 摘要；清洗后无有效内容返回 None（容器刚建就死、日志未落盘）。

    返回 None 时调用方**不要**落空摘要——行形状应与从前一致，别塞一个空 dict 占位。
    """
    lines = clean_log_lines(raw)
    if not lines:
        return None
    tail, char_clipped = _clip(lines[-TAIL_LINES:], TAIL_MAX_CHARS)
    if not tail:
        return None
    found = extract_traceback(lines)
    traceback = found[0] if found is not None else None
    traceback_clipped = found is not None and found[1] >= TRACEBACK_MAX_LINES
    lines_clipped = len(lines) > TAIL_LINES
    return CrashLog(
        tail=tail,
        traceback=traceback,
        lines=len(lines),
        truncated=char_clipped or lines_clipped or traceback_clipped,
    )
