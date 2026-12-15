"""Alembic 迁移链静态检查（不连库）。

只读 ScriptDirectory，不触碰真实 PostgreSQL——与 tests/ 其余用例同样不依赖外部栈。
"""

from __future__ import annotations

from alembic.script import ScriptDirectory

from scripts.init_db import _alembic_config


def test_single_head() -> None:
    """迁移链必须只有一个 head：多头会让 upgrade head 报错、存量库启动失败。"""
    heads = ScriptDirectory.from_config(_alembic_config()).get_heads()
    assert len(heads) == 1, f"迁移链存在多头，upgrade head 无法确定目标：{heads}"
