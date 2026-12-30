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


def test_multimodal_column_comments_migration_matches_orm() -> None:
    """ORM 列注释改动必须由迁移显式 alter_column 落到存量库（与 ORM 现值一致）。"""
    from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping
    from llmpod.models import ModelEndpoint, RequestLog

    expected = {
        ("model_endpoint", "protocol"): ModelEndpoint.__table__.c.protocol.comment,
        ("model_endpoint", "operations"): ModelEndpoint.__table__.c.operations.comment,
        ("request_log", "image_size_tier"): RequestLog.__table__.c.image_size_tier.comment,
        ("request_log", "image_size"): RequestLog.__table__.c.image_size.comment,
        ("voice_mapping", "display_name"): VoiceMapping.__table__.c.display_name.comment,
    }
    script = ScriptDirectory.from_config(_alembic_config())
    module = script.get_revision("0036_multimodal_column_comments").module
    captured: dict[tuple[str, str], str | None] = {}

    class _Op:
        def alter_column(self, table: str, column: str, **kwargs) -> None:
            captured[(table, column)] = kwargs.get("comment")

        def execute(self, sql: str) -> None:
            cap.append(sql)

    cap: list[str] = []
    original = module.op
    module.op = _Op()
    try:
        module.upgrade()
    finally:
        module.op = original
    assert any("lock_timeout" in sql for sql in cap)
    assert captured == expected
