"""用 PostgreSQL 验证实时看板两段时间窗口的筛选范围。"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from llmpod.apps.webserver.services.dashboard.dashboard_realtime_service import RealtimeFilter, load_log_window_stats
from llmpod.models import RequestLog

pytestmark = pytest.mark.postgres


async def test_filter_applies_to_both_log_windows(pg_engine):
    async with pg_engine.begin() as conn:
        await conn.run_sync(RequestLog.__table__.create)

    now = datetime.now(timezone.utc)
    hour = timedelta(hours=1)
    async with async_sessionmaker(pg_engine).begin() as db:
        for minutes in (10, 80):
            for model, reason in (("one", "stop"), ("two", "length")):
                db.add(
                    RequestLog(
                        request_id=f"{model}-{minutes}",
                        api_key_id=1,
                        model_alias=model,
                        operation="openai.chat",
                        finish_reason=reason,
                        created_at=now - timedelta(minutes=minutes),
                    )
                )
        await db.flush()
        for model, expected in ((None, 0.5), ("one", 0.0), ("two", 1.0)):
            stats = await load_log_window_stats(
                db, now - 2 * hour, now - hour, now - hour, now, RealtimeFilter(model=model)
            )
            assert (stats.trunc_cur, stats.trunc_prev) == (expected, expected)
