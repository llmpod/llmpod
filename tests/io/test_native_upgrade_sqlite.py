"""使用临时 SQLite 数据库验证节点升级、异常中断与回滚。"""

from contextlib import closing
import sqlite3
import threading
from unittest.mock import AsyncMock, Mock

import pytest

import llmpod
from llmpod.apps.node import native_upgrade as upgrade
from llmpod.apps.node.native_launcher import Installation
from _native_installation import NEW, OLD, make_installation

PATCH = "26.10.1.1"


@pytest.fixture
def install(tmp_path):
    layout = make_installation(tmp_path)
    with closing(sqlite3.connect(layout.db)) as db:
        db.execute("create table tasks (task integer)")
        db.execute("insert into tasks values (7)")
        db.commit()
    return layout


def activate(install, version=NEW):
    (install.stage / "src").mkdir(parents=True)
    (install.stage / "src/VERSION").write_text(version)
    install.propose(version, "node-1")
    install.activate()


async def test_registration_cleans_old_runtime_outside_event_loop(install, monkeypatch):
    activate(install)
    monkeypatch.setenv("LLMPOD_HOME", str(install.home))
    monkeypatch.setattr(llmpod, "__version__", NEW)
    report = AsyncMock()
    native = upgrade.NativeUpgrader(Mock(), Mock(), report, Mock(), data_link=Mock())
    loop_thread = threading.get_ident()

    def cleanup():
        assert threading.get_ident() != loop_thread
        assert not install.pending.exists()
        install.cleanup()

    monkeypatch.setattr(native.install, "cleanup", cleanup)
    await native.registered("node-1")
    assert not install.stage.exists()
    assert not install.result.exists()
    assert report.await_args.args[0].result == "success"


@pytest.mark.parametrize("version,identity", [(OLD, "node-1"), (NEW, "different")])
def test_unconfirmed_switch_restores_database_and_identity(install, version, identity):
    activate(install)
    with closing(sqlite3.connect(install.db)) as db:
        db.execute("drop table tasks")
    (install.data / "node_id").write_text(identity)
    with pytest.raises(ValueError):
        install.registered(version, identity)
    # A new process only has the persistent volume to infer the rollback state.
    reboot = Installation(install.home)
    reboot.recover("interrupted")
    reboot.recover("repeat")
    assert (reboot.src / "VERSION").read_text() == OLD
    assert (reboot.data / "node_id").read_text() == "node-1"
    assert not reboot.stage.exists()
    with closing(sqlite3.connect(reboot.db)) as db:
        assert db.execute("select * from tasks").fetchall() == [(7,)]
    assert reboot.registered(OLD, "node-1")["detail"] == "interrupted"
    activate(reboot)


def test_committed_update_survives_restart_and_is_next_rollback_target(install):
    activate(install)
    assert install.registered(NEW, "node-1")["target_version"] == NEW
    assert not install.pending.exists() and not install.snapshot.exists()
    install.recover("reboot after ack")
    assert (install.src / "VERSION").read_text() == NEW
    activate(install, PATCH)
    assert (install.src / "VERSION").read_text() == PATCH
    install.recover("candidate failed")
    assert (install.src / "VERSION").read_text() == NEW
    assert not install.stage.exists()


@pytest.mark.parametrize("requested", [False, True])
def test_interrupted_staging_does_not_switch_or_overwrite_tasks(install, requested):
    install.stage.mkdir(parents=True)
    (install.stage / "part").write_bytes(b"incomplete")
    if requested:
        install.propose(NEW, "node-1")
    before = install.db.read_bytes()
    install.recover("interrupted")
    assert not install.stage.exists() and not install.request.exists()
    assert (install.src / "VERSION").read_text() == OLD
    assert install.db.read_bytes() == before


def test_interruption_between_directory_renames(install):
    # 候选目录丢失，当前版本挪入备份后第二次 rename 会失败。
    install.stage.mkdir(parents=True)
    install.propose(NEW, "node-1")
    with pytest.raises(FileNotFoundError):
        install.activate()
    assert install.pending.exists() and not install.src.exists()
    Installation(install.home).recover("reboot")
    assert (install.src / "VERSION").read_text() == OLD
    assert not install.stage.exists()


@pytest.mark.parametrize("dedicated", [False, True])
def test_runtime_swaps_recover_identity_and_block_only_failed_target(install, dedicated):
    (install.home / "bin").mkdir()
    if dedicated:
        (install.home / "bin/.dedicated").touch()
    entry = "runtime/bin" if dedicated else "bin"
    (install.home / entry).mkdir(exist_ok=True)
    (install.home / entry / "launcher.py").write_text("old")
    (install.stage / "runtime").mkdir(parents=True)
    (install.stage / entry).mkdir()
    (install.stage / entry / "launcher.py").write_text("candidate")
    (install.stage / "runtime/ID").write_text("candidate")
    activate(install)
    assert install.runtime_id == "candidate"
    assert (install.home / entry / "launcher.py").read_text() == "candidate"
    reboot = Installation(install.home)
    reboot.recover("candidate exited")
    assert reboot.runtime_id == "base"
    assert (install.home / entry / "launcher.py").read_text() == "old"
    assert reboot.blocked("node-1", NEW)
    assert not reboot.blocked("node-2", NEW)
    assert not reboot.blocked("node-1", PATCH)
    activate(reboot)
    assert reboot.registered(NEW, "node-1")["target_version"] == NEW
