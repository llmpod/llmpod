"""使用实际 asyncpg 驱动验证日志批次的事务隔离。"""

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from llmpod.apps.proxyserver.bodystore import LocalFileBodyStore
from llmpod.apps.proxyserver.request_logger import RequestLogger, RequestLogRecord
from llmpod.models import RequestLog

pytestmark = pytest.mark.postgres


async def test_oversized_finish_reason_only_rejects_its_own_row(pg_engine, tmp_path, caplog):
    async with pg_engine.begin() as conn:
        await conn.run_sync(RequestLog.__table__.create)
    sessions = async_sessionmaker(pg_engine)
    logger = RequestLogger(sessions.begin, LocalFileBodyStore(root=tmp_path))

    async def write(request_id, reason):
        record = RequestLogRecord(1, "model", "openai.chat", "success", request_id=request_id, finish_reason=reason)
        await logger.log(record)

    await asyncio.gather(write("first", "stop"), write("bad", "x" * 33), write("last", "length"))
    async with sessions() as db:
        saved = await db.scalars(select(RequestLog.request_id).order_by(RequestLog.request_id))
        assert list(saved) == ["first", "last"]
    assert "request_id=bad" in caplog.text
