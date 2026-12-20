"""真实 PostgreSQL 测试仅使用本机专用测试库，每个用例独占临时 schema。"""

import os
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema


@pytest.fixture
async def pg_engine():
    raw = os.environ.get("LLMPOD_TEST_PG_URL")
    if not raw:
        pytest.skip("未配置 LLMPOD_TEST_PG_URL")
    url = make_url(raw)
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host not in {"127.0.0.1", "::1", "localhost"}
        or url.database != "llmpod_tunnel_test"
        or url.query
    ):
        pytest.fail("LLMPOD_TEST_PG_URL 必须是本机 llmpod_tunnel_test 的 asyncpg URL，且不含查询参数")

    schema = f"test_{uuid4().hex}"
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
        try:
            yield engine
        finally:
            async with engine.begin() as conn:
                await conn.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()
