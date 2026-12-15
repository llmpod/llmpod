"""addnode 引导脚本结构守卫：顶层语句不得调用尚未定义的函数。

既有 addnode 测试都把单个函数体抠出来单独执行，无法发现「调用在前、定义在后」——
`bootstrap_confirm_or_exit` 曾这样漏到线上（set -e 下直接 command not found 退出）。
本文件只做静态扫描，不执行脚本。
"""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[2] / "scripts" / "addnode_template.sh"

_DEF_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{\s*$")


def _top_level_statements(lines: list[str]):
    """产出 (行号, 文本) 的顶层语句：跳过注释、空行与函数体内部。

    函数体内调用晚定义的函数是合法的（调用发生在定义之后），只有顶层语句受
    「自上而下执行」约束。
    """
    depth = 0
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if depth == 0 and not stripped.startswith("#") and stripped:
            yield lineno, line
        # 花括号数量只用于粗判函数体边界；脚本内没有跨行的顶层花括号字面量。
        opens = line.count("{")
        closes = line.count("}")
        depth = max(0, depth + opens - closes)


def _definitions(lines: list[str]) -> dict[str, int]:
    defs: dict[str, int] = {}
    for lineno, line in enumerate(lines, 1):
        match = _DEF_RE.match(line)
        if match:
            defs.setdefault(match.group(1), lineno)
    return defs


def test_top_level_calls_precede_nothing():
    lines = TEMPLATE.read_text().splitlines()
    defs = _definitions(lines)
    assert defs, "未识别到任何函数定义，正则可能已与模板脱节"

    problems = []
    for lineno, line in _top_level_statements(lines):
        if _DEF_RE.match(line):
            continue
        for name, def_lineno in defs.items():
            # 首字符前不能是标识符字符，避免命中 promotion_xxx / x_bootstrap 等。
            if re.search(rf"(^|[^A-Za-z0-9_.-]){re.escape(name)}(\s|\\)", line) and lineno < def_lineno:
                problems.append(f"第 {lineno} 行调用 {name}，但定义在第 {def_lineno} 行")
                break

    assert not problems, "以下函数在定义之前被调用（set -e 下会 command not found 中止）：\n" + "\n".join(problems)
