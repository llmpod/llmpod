"""udocker 冷启动要先展开镜像，等待开始执行和等待展开使用不同的时限。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from llmpod.apps.manager import dispatch
from llmpod.apps.manager.deployment import reconciler
from llmpod.apps.manager.deployment.task_ops import instance_start_key
from llmpod.config.constants import InstanceStatus, TaskStatus
from llmpod.apps.manager.deployment.models import Instance
from llmpod.apps.manager.tasks.task import Task


@pytest.mark.parametrize(
    ("backend", "status", "age", "expected_error"),
    [
        ("udocker", TaskStatus.RUNNING, 420, None),
        ("udocker", TaskStatus.RUNNING, 1201, "udocker"),
        ("udocker", TaskStatus.PENDING, 301, "容器启动超时"),
        ("docker", TaskStatus.RUNNING, 301, "容器启动超时"),
        (None, TaskStatus.RUNNING, 301, "容器启动超时"),
    ],
)
async def test_wait_for_container(monkeypatch, backend, status, age, expected_error):
    node = SimpleNamespace(info=SimpleNamespace(capabilities=[backend])) if backend else None
    monkeypatch.setattr(dispatch, "_get_hub", lambda: {"n1": node})
    fail = AsyncMock()
    advance = AsyncMock()
    monkeypatch.setattr(reconciler, "fail_deployment", fail)
    monkeypatch.setattr(reconciler, "_goto_phase", advance)
    row = Instance(instance_id="i1", assigned_node="n1", status=InstanceStatus.STARTING)
    task = Task(status=status, created_at=datetime.now(timezone.utc) - timedelta(seconds=age))
    await reconciler._wait_rows(
        "d1",
        [row],
        "START_HEAD",
        "WAIT_HEAD_READY",
        target=frozenset({InstanceStatus.RUNNING, InstanceStatus.READY}),
        backfill=InstanceStatus.RUNNING,
        fail_msg="启动失败",
        latest={instance_start_key(row): task},
    )
    advance.assert_not_awaited()
    if expected_error is None:
        fail.assert_not_awaited()
    else:
        fail.assert_awaited_once()
        assert expected_error in fail.await_args.kwargs["error"]


def test_missing_assignment_has_no_capabilities():
    assert not dispatch.node_has_capability(None, "udocker")
