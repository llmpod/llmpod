"""版本号解析。"""

import re

# 版本号形态：1-4 个数值段（日历版本号 yy.m.d，当天追加发布 yy.m.d.n），
# 可带 -beta / -test 之类预发布后缀（不参与比较，仅选通道）。段之间必须是单个点。
_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?(?:[-][0-9A-Za-z.-]+)?$")


def parse_version(raw: str) -> tuple[int, int, int, int] | None:
    """把版本串解析成可比较的数值元组；不成形返回 None。

    日历版本号体系：``yy.m.d``（如 26.9.3），当天追加发布追加第 4 段
    （26.9.3.1）。比较按段数值进行，缺段补 0——``26.9.3`` 等价于
    ``26.9.3.0``，因此 ``26.9.3.1 > 26.9.3``、``26.9.4 > 26.9.3.9``。
    容忍 ``v`` 前缀与首尾空白；预发布后缀（``-beta`` / ``-test``）不参与比较。
    """
    match = _VERSION_RE.match(raw.strip().lstrip("vV"))
    if match is None:
        return None
    parts = [int(g or 0) for g in match.groups()[:4]]
    return parts[0], parts[1], parts[2], parts[3]
