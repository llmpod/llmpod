"""旧版 Docker 升级器没有本地回滚记录，管理端只放行明确的替换前失败。"""

from datetime import timedelta

import pytest

from llmpod.apps.manager.nodes.models import NodeUpgrade
from llmpod.models import Node
from llmpod.apps.manager import node_upgrade_service

SOURCE = "26.12.18"
TARGET = "26.12.23-beta"


class _UpgradeDB:
    def __init__(self):
        self.nodes = {"n": Node(id="n", version=SOURCE)}
        self.records = {}

    async def get(self, model, key, *, with_for_update):
        assert with_for_update
        if model is Node:
            return self.nodes.get(key)
        assert model is NodeUpgrade
        return self.records.get(key)

    def add(self, record):
        self.records[record.node_id, record.target_version] = record


@pytest.mark.parametrize("result", [None, "create_failed", "start_failed", "not_ready", "unknown_error", "success"])
async def test_rollback_or_unconfirmed_attempt_blocks_same_target_even_after_manual_retry(result):
    db = _UpgradeDB()
    attempt = await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True)
    assert attempt
    if result:
        await node_upgrade_service.record_upgrade_result(db, "n", TARGET, attempt, result, "")
    record = db.records["n", TARGET]
    record.proposed_at -= timedelta(days=1)
    assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True) is None

    retry = await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=False)
    assert retry and retry != attempt
    await node_upgrade_service.record_upgrade_result(db, "n", TARGET, attempt, "pull_failed", "")
    assert record.attempt_id == retry
    await node_upgrade_service.record_upgrade_result(db, "n", TARGET, retry, "pull_failed", "")
    record.proposed_at -= timedelta(days=1)
    assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True) is None
    assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, "26.12.24", auto=True)


@pytest.mark.parametrize(
    ("result", "error_class"),
    [
        ("pull_failed", "network"),
        ("unknown_error", "docker_unavailable"),
        ("unknown_error", "suspend_failed"),
        ("unknown_error", "snapshot_failed"),
    ],
)
async def test_failure_before_replacement_retries_after_durable_cooldown(result, error_class):
    db = _UpgradeDB()
    attempt = await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=False)
    await node_upgrade_service.record_upgrade_result(db, "n", TARGET, attempt, result, error_class)
    record = db.records["n", TARGET]
    assert record.status == "retryable"
    assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True) is None
    record.proposed_at -= timedelta(seconds=node_upgrade_service.REPROPOSE_COOLDOWN + 1)
    retry = await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True)
    assert retry and retry != attempt
    await node_upgrade_service.record_upgrade_result(db, "n", TARGET, attempt, "pull_failed", "")
    assert record.status == "pending" and record.attempt_id == retry


async def test_stale_node_version_cannot_propose_upgrade():
    db = _UpgradeDB()
    db.nodes["n"].version = TARGET
    assert await node_upgrade_service.reserve_upgrade(db, "n", SOURCE, TARGET, auto=True) is None
    assert await node_upgrade_service.reserve_upgrade(db, "removed", SOURCE, TARGET, auto=False) is None
    assert not db.records
