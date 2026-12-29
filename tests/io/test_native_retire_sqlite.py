"""使用节点任务数据库验证在线注销的清理范围。"""

from contextlib import closing
import sqlite3

import pytest

from llmpod.apps.node.native import retire
from llmpod.apps.node.native.launcher import Installation
from llmpod.config.settings import settings
from llmpod.tunnel.schemas.cleanup import NodeCleanupReport


@pytest.fixture
def retired(tmp_path, monkeypatch):
    home = tmp_path / "llmpod"
    install = Installation(home)
    install.data.mkdir(parents=True)
    install.lock.touch()
    (install.data / "decommissioned").touch()
    (install.data / "guardian.json").write_text("{}")
    (install.data / "proot.json").write_text("{}")
    (install.data / "upgrade-rollbacks.json").write_text("[]")
    with closing(sqlite3.connect(install.db)) as db:
        db.execute("CREATE TABLE local_tasks (node_id TEXT)")
    (home / ".env").write_text("LLMPOD_NODE_NAME=test")
    (home / "logs").mkdir()
    (home / "logs/node.log").write_text("log")
    (home / "tmp").mkdir()
    mountinfo = tmp_path / "mountinfo"
    mountinfo.touch()
    monkeypatch.setattr(retire, "_MOUNTINFO", mountinfo)
    monkeypatch.delenv("LLMPOD_GUARDED", raising=False)
    return install


def test_purge_foreground_removes_empty_installation(retired):
    report = NodeCleanupReport()
    retire.purge_installation(retired, report)
    assert not report.warnings
    assert not retired.home.exists()


@pytest.mark.parametrize(
    "name", ["models/notes", "logs/user.log", "data/local.db", "data/node.sock", "tmp/file", "user.sh"]
)
def test_purge_keeps_unrecognized_files_and_allows_reinstall(retired, name):
    path = retired.home / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("user")
    report = NodeCleanupReport()
    retire.purge_installation(retired, report)
    assert report.warnings
    assert path.read_text() == "user"
    assert retired.lock.is_file() and (retired.data / "decommissioned").is_file()
    assert not retired.db.exists() and not (retired.home / ".env").exists()
    assert not (retired.home / "logs/node.log").exists()


@pytest.mark.parametrize("reason", ["bind", "link", "hardlink", "models", "repo", "other_tasks"])
def test_purge_does_not_follow_links_mounts_or_shared_state(retired, reason, monkeypatch):
    target = retired.home / "logs/node.log"
    if reason == "bind":
        retire._MOUNTINFO.write_text(f"1 2 0:1 /root {target.parent} rw - ext4 /dev/root rw\n")
    elif reason == "link":
        external = retired.home.parent / "external"
        target.parent.rename(external)
        target.parent.symlink_to(external)
    elif reason == "hardlink":
        (retired.home.parent / "copy").hardlink_to(target)
    elif reason == "models":
        monkeypatch.setattr(settings, "model_store_dir", str(target.parent))
    elif reason == "repo":
        monkeypatch.setattr(settings, "udocker_repo_dir", str(target.parent))
    else:
        with closing(sqlite3.connect(retired.db)) as db:
            db.execute("INSERT INTO local_tasks VALUES ('other')")
            db.commit()
    report = NodeCleanupReport()
    retire.purge_installation(retired, report)
    assert report.warnings
    assert not (retired.home / ".env").exists()
    if reason == "other_tasks":
        assert retired.db.is_file()
    else:
        assert target.read_text() == "log"
