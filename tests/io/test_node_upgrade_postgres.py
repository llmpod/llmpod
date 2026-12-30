"""Docker 首次跨版本升级，独立事务验证并发去重和管理端重启。"""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

import llmpod
from llmpod.apps.manager import app, dispatch
from llmpod.apps.manager.nodes.models import NodeUpgrade
from llmpod.models import Base, Node
from llmpod.apps.manager import node_upgrade_service
from llmpod.tunnel.core.hub import Hub
from llmpod.tunnel.entity.errors import NodeOffline
from llmpod.tunnel.schemas import NodeReport

pytestmark = pytest.mark.postgres

SOURCE = "26.12.18"
TARGET = llmpod.__version__


@pytest.fixture
async def sessions(pg_engine):
    async with pg_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Node.__table__, NodeUpgrade.__table__])
    factory = async_sessionmaker(pg_engine, expire_on_commit=False)
    async with factory.begin() as db:
        db.add(Node(id="n", version=SOURCE, cluster_id=1, hostname="h", ip="10.0.0.1"))
    return factory


async def test_only_one_auto_proposal_survives_concurrent_managers(sessions):
    async def claim():
        async with sessions.begin() as db:
            return await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True)

    claims = await asyncio.gather(*(claim() for _ in range(8)))
    assert sum(claim is not None for claim in claims) == 1
    async with sessions.begin() as db:
        record = await db.get(NodeUpgrade, ("n", TARGET))
        record.proposed_at -= timedelta(days=1)
    assert await claim() is None
    async with sessions.begin() as db:
        assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, "26.12.24", auto=True)


async def test_reconnect_after_failed_send_keeps_reservation(sessions, monkeypatch):
    hub = Hub()
    monkeypatch.setattr(app, "node_hub", hub)
    monkeypatch.setattr(dispatch, "get_db_context", sessions.begin)
    monkeypatch.setattr(dispatch.settings, "node_auto_upgrade", True)
    monkeypatch.setattr(dispatch, "_UPGRADE_PROPOSE_AT", {})
    info = NodeReport(version=SOURCE, capabilities=["docker"])

    async def fail_after_commit(method, params):
        async with sessions() as db:
            record = await db.get(NodeUpgrade, ("n", TARGET))
            assert record.status == "pending" and record.source_version == SOURCE
        raise NodeOffline("lost")

    first = AsyncMock()
    first.send_notification.side_effect = fail_after_commit
    hub.register("n", first, info)
    sent, _ = await dispatch.send_node_upgrade("n", SOURCE)
    assert not sent
    first.send_notification.assert_awaited_once()

    dispatch._UPGRADE_PROPOSE_AT.clear()
    second = AsyncMock()
    hub.register("n", second, info)
    sent, _ = await dispatch.send_node_upgrade("n", SOURCE)
    assert not sent
    second.send_notification.assert_not_awaited()
    sent, _ = await dispatch.send_node_upgrade("n", SOURCE, auto=False)
    assert sent


async def test_reported_rollback_persists_and_confirmation_does_not_rearm(sessions):
    async with sessions.begin() as db:
        await node_upgrade_service.record_rollback(db, "n", SOURCE, TARGET)
        await node_upgrade_service.record_rollback(db, "n", SOURCE, TARGET)
    async with sessions.begin() as db:
        assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True) is None
        assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=False)
    async with sessions.begin() as db:
        await node_upgrade_service.confirm_upgrade(db, "n", TARGET)
    async with sessions.begin() as db:
        assert (await db.get(NodeUpgrade, ("n", TARGET))).status == "confirmed"
        assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True) is None
