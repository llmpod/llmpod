"""Packaged Node update protocol, including rollback across process restarts."""

from contextlib import closing
import fcntl
import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

import llmpod
from llmpod.apps.node import native_upgrade as upgrade
from llmpod.apps.node import native_cli, native_launcher
from llmpod.apps.node.native_launcher import Installation

OLD = "26.9.30"
NEW = "26.10.1"
PATCH = "26.10.1.1"


@pytest.mark.parametrize("dedicated", [False, True])
def test_cli_distinguishes_installation_named_runtime_from_dedicated_entry(dedicated):
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        base.chmod(0o755)
        home = base if dedicated else base / "runtime"
        entry = base / "runtime/bin"
        entry.mkdir(parents=True)
        if dedicated:
            (home / "bin").mkdir()
            (home / "bin/.dedicated").touch()
        (home / ".env").touch()
        launcher = entry / "llmpod-node"
        shutil.copy(Path(__file__).parents[2] / "scripts/udocker/llmpod-node", launcher)
        python = home / "runtime/python/bin/python3"
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\necho "$LLMPOD_HOME"\n')
        python.chmod(0o755)

        # Exercise the unprivileged entry even when pytest runs as root.
        def invoke(path):
            return subprocess.run(
                [launcher, "version"],
                user=os.geteuid() or 65534,
                env={"PATH": os.defpath, "LLMPOD_HOME": str(path)},
                capture_output=True,
                text=True,
            )

        result = invoke(home)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == str(home)
        assert invoke(entry).returncode != 0


def test_background_start_transfers_lock_and_detaches(install, monkeypatch):
    monkeypatch.setattr(Installation, "prepare", lambda self: None)
    monkeypatch.setenv("LLMPOD_HOME", str(install.home))
    monkeypatch.setattr(sys, "argv", ["launcher.py", "start"])
    # Keep the inherited lock in a real child without starting a network client.
    spawn = subprocess.Popen
    children = []

    def spawn_probe(args, **kwargs):
        assert args[-2] == "background" and kwargs["pass_fds"] == (int(args[-1]),)
        probe = "import time; print('detached', flush=True); time.sleep(30)"
        children.append(spawn([sys.executable, "-c", probe], **kwargs))
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", spawn_probe)
    try:
        native_launcher.main()
        (child,) = children
        assert os.getsid(child.pid) == child.pid
        assert (install.home / "logs/node.log").is_file()
        with pytest.raises(SystemExit, match="already running"):
            native_launcher.main()
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=5)


@pytest.fixture
def install(tmp_path):
    layout = Installation(tmp_path)
    layout.src.mkdir()
    (layout.src / "VERSION").write_text(OLD)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime/ID").write_text("base")
    layout.data.mkdir()
    layout.lock.touch()
    (layout.data / "node_id").write_text("node-1")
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


def test_stale_owner_cannot_control_an_unrelated_lock_holder(install):
    with install.lock.open("w+b") as lock:
        install.record(lock.fileno(), os.getpid(), True)
        assert native_cli.manage(install, ["status"]) == 3
        assert native_cli.manage(install, ["stop"]) == 0
        fcntl.flock(lock, fcntl.LOCK_EX)
        for command in ("status", "stop", "restart"):
            with pytest.raises(SystemExit, match="无法核实"):
                native_cli.manage(install, [command])
        with pytest.raises(SystemExit, match="先停止"):
            native_cli.manage(install, ["uninstall", "--yes"])


@pytest.mark.parametrize("marker", ["request", "pending"])
def test_uninstall_does_not_remove_recovery_files(install, marker):
    path = getattr(install, marker)
    path.touch()
    with pytest.raises(SystemExit, match="升级或安装恢复"):
        native_cli.manage(install, ["uninstall", "--yes"])
    assert path.is_file() and install.src.is_dir()


def test_uninstall_protects_nested_bind_mounts(install, monkeypatch):
    monkeypatch.setenv("LLMPOD_MODEL_STORE_DIR", str(install.home / "models"))
    mount = str(install.src / "mounted models").replace(" ", r"\040")
    monkeypatch.setattr(Path, "read_text", lambda *args, **kwargs: f"1 2 0:3 / {mount} rw - tmpfs tmpfs rw")
    with pytest.raises(SystemExit, match="挂载点"):
        native_cli._check_program_paths(install.home, ["src", "runtime"])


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


@pytest.mark.parametrize("value", ["../bad", "26.12.2/..", "x", "1.2", OLD])
def test_invalid_or_existing_target(install, value):
    with pytest.raises(ValueError):
        install.propose(value, "node-1")
    assert not install.request.exists()


def archive(version, runtime=b"base", path="src/llmpod/apps/node/app.py"):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as out:
        for path, content in [
            ("src/VERSION", version.encode()),
            ("src/RUNTIME", runtime),
            ("src/RUNTIME.arm64", runtime),
            (path, b"#"),
        ]:
            item = tarfile.TarInfo(path)
            item.size = len(content)
            item.mode = 0o755
            out.addfile(item, io.BytesIO(content))
    return stream.getvalue()


@pytest.mark.parametrize("fault", ["checksum", "version", "runtime", "escape", "redirect", None])
def test_verify_download_before_extraction(install, monkeypatch, fault):
    payload = archive(
        OLD if fault == "version" else NEW,
        runtime=b"different" if fault == "runtime" else b"base",
        path="src/../../../data/node_id" if fault == "escape" else "src/llmpod/apps/node/app.py",
    )
    digest = hashlib.sha256(payload).hexdigest() if fault != "checksum" else "0" * 64
    url = "https://updates.example.org/llmpod-node-26.10.1-src.tar.gz"

    def handle(request):
        if str(request.url) == url + ".sha256":
            return httpx.Response(200, content=digest.encode())
        assert str(request.url) == url
        if fault == "redirect":
            return httpx.Response(302, headers={"Location": "http://elsewhere.example.org/"})
        return httpx.Response(200, content=payload)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(upgrade.httpx, "Client", lambda **kwargs: client)
    args = (install, NEW, "https://updates.example.org/", "")
    if fault:
        with pytest.raises((ValueError, httpx.HTTPStatusError)):
            upgrade.stage_release(*args)
        if fault in ("checksum", "redirect"):
            assert not (install.stage / "src").exists()
        assert (install.data / "node_id").read_text() == "node-1"
    else:
        upgrade.stage_release(*args)
        assert (install.stage / "src/llmpod/apps/node/app.py").is_file()
    assert (install.src / "VERSION").read_text() == OLD


@pytest.mark.parametrize(
    ("machine", "arch", "marker"),
    [("x86_64", "amd64", "RUNTIME"), ("aarch64", "arm64", "RUNTIME.arm64"), ("arm64", "arm64", "RUNTIME.arm64")],
)
def test_runtime_download_uses_only_the_local_architecture(install, monkeypatch, machine, arch, marker):
    monkeypatch.setattr(platform, "machine", lambda: machine)
    digest = "a" * 64
    (install.src / marker).write_text(digest)
    assert upgrade.required_runtime(install.src) == digest
    other = "RUNTIME.arm64" if arch == "amd64" else "RUNTIME"
    (install.src / other).write_text("b" * 64)
    assert upgrade.required_runtime(install.src) == digest
    install.stage.mkdir(parents=True)
    monkeypatch.setattr(upgrade, "check_idle", lambda home: None)
    requests = []

    def handle(request):
        requests.append(str(request.url))
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(upgrade.httpx, "Client", lambda **kwargs: client)
    with pytest.raises(httpx.HTTPStatusError):
        upgrade.stage_runtime(install, digest, "https://updates.example.org/", "")
    assert requests == [f"https://updates.example.org/llmpod-runtime-{digest}-linux-{arch}.tar.gz"]
    (install.src / marker).unlink()
    with pytest.raises(ValueError, match=arch):
        upgrade.required_runtime(install.src)


def test_unknown_architecture_is_rejected(install, monkeypatch):
    monkeypatch.setattr(platform, "machine", lambda: "armv7l")
    with pytest.raises(ValueError, match="armv7l"):
        upgrade.required_runtime(install.src)


def test_no_http_download(install):
    with pytest.raises(ValueError, match="HTTPS"):
        upgrade.stage_release(install, NEW, "http://updates.example.org", "")


async def test_notifications_are_deduplicated_and_only_switch_after_staging(install, monkeypatch):
    monkeypatch.setenv("LLMPOD_HOME", str(install.home))
    monkeypatch.setattr(llmpod, "__version__", OLD)
    agent = SimpleNamespace(maintenance=False, suspend_for_upgrade=AsyncMock())
    settings = SimpleNamespace(node_release_url="https://updates.example.org", node_release_ca="")
    report, switch = AsyncMock(), Mock()
    link = SimpleNamespace(paused=False, suspend=AsyncMock(), resume=AsyncMock())
    native = upgrade.NativeUpgrader(settings, agent, report, switch, data_link=link)
    await native.registered("node-1")
    await native.handle_upgrade({"target_version": OLD})
    assert native.task is None
    stage = Mock(side_effect=OSError("interrupted"))
    monkeypatch.setattr(upgrade, "stage_release", stage)
    await native.handle_upgrade({"target_version": NEW})
    await native.task
    assert report.await_args.args[0].result == "pull_failed"
    link.suspend.assert_not_awaited()
    agent.suspend_for_upgrade.assert_not_awaited()
    stage.reset_mock(side_effect=True)
    for _ in range(2):
        await native.handle_upgrade({"target_version": NEW, "image_ref": "ignored"})
    assert not native.busy
    await native.task
    stage.assert_called_once_with(native.install, NEW, settings.node_release_url, "")
    link.suspend.assert_awaited_once()
    link.resume.assert_not_awaited()
    agent.suspend_for_upgrade.assert_awaited_once()
    switch.assert_called_once()
    assert install.request.exists()


async def test_failed_native_switch_resumes_tunnel(install, monkeypatch):
    monkeypatch.setenv("LLMPOD_HOME", str(install.home))
    monkeypatch.setattr(llmpod, "__version__", OLD)
    monkeypatch.setattr(upgrade, "stage_release", Mock())
    agent = SimpleNamespace(maintenance=False, suspend_for_upgrade=AsyncMock(), resume_after_upgrade=AsyncMock())
    link = SimpleNamespace(paused=False, suspend=AsyncMock(), resume=AsyncMock())
    settings = SimpleNamespace(node_release_url="https://updates.example.org", node_release_ca="")
    report, switch = AsyncMock(), Mock()
    native = upgrade.NativeUpgrader(settings, agent, report, switch, data_link=link)
    monkeypatch.setattr(native.install, "propose", Mock(side_effect=OSError("disk full")))
    await native.registered("node-1")
    await native.handle_upgrade({"target_version": NEW + "-beta"})
    await native.task
    link.suspend.assert_awaited_once()
    agent.resume_after_upgrade.assert_awaited_once()
    link.resume.assert_awaited_once()
    assert report.await_args.args[0].result == "create_failed"
    switch.assert_not_called()


def test_interruption_between_directory_renames(install, monkeypatch):
    from pathlib import Path

    rename = Path.rename

    def interrupted(self, dest):
        if self == install.stage / "src":
            raise OSError("interrupted before activation")
        return rename(self, dest)

    monkeypatch.setattr(Path, "rename", interrupted)
    with pytest.raises(OSError):
        activate(install)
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


@pytest.mark.parametrize("fault", ["denied", "busy", "task", "revoked", "late_busy", "late_task", None])
async def test_auto_proposal_rechecks_manager_before_cutover(install, monkeypatch, fault):
    monkeypatch.setenv("LLMPOD_HOME", str(install.home))
    monkeypatch.setattr(llmpod, "__version__", OLD)
    monkeypatch.setattr(upgrade, "stage_release", lambda *_: (install.stage / "runtime").mkdir(parents=True))
    report, switch = AsyncMock(), Mock()
    settings = SimpleNamespace(node_release_url="https://updates.example.org", node_release_ca="")
    agent = SimpleNamespace(
        maintenance=False, has_inflight_tasks=False, suspend_for_upgrade=AsyncMock(), resume_after_upgrade=AsyncMock()
    )
    link = SimpleNamespace(paused=False, suspend=AsyncMock(), resume=AsyncMock())
    native = upgrade.NativeUpgrader(settings, agent, report, switch, data_link=link)

    async def confirm(params):
        late = bool(link.suspend.await_count)
        agent.has_inflight_tasks = fault == "task" or (late and fault == "late_task")
        allowed = fault != "denied" and not (late and fault == "revoked")
        await native.confirm({"request": params["request"], "allowed": allowed})

    def check_idle(home):
        if fault == "busy" or (fault == "late_busy" and link.suspend.await_count):
            raise RuntimeError("busy")

    monkeypatch.setattr(upgrade, "check_idle", check_idle)
    native.ask_manager = confirm
    await native.registered("node-1")
    await native.handle_upgrade({"target_version": NEW, "auto": True})
    await native.task
    if not fault:
        switch.assert_called_once()
        agent.suspend_for_upgrade.assert_awaited_once()
        report.assert_not_awaited()
        return
    agent.suspend_for_upgrade.assert_not_awaited()
    switch.assert_not_called()
    assert not install.stage.exists() and not install.request.exists()
    assert report.await_args.args[0].result == "create_failed"
    if fault in {"denied", "busy", "task"}:
        link.suspend.assert_not_awaited()
        link.resume.assert_not_awaited()
    else:
        link.resume.assert_awaited_once()


@pytest.mark.parametrize(("machine", "proot"), [("x86_64", "x86_64"), ("aarch64", "arm64"), ("arm64", "arm64")])
def test_auto_probe_falls_back_if_p1_did_not_accelerate(install, monkeypatch, machine, proot):
    monkeypatch.setattr(platform, "machine", lambda: machine)

    def run(cmd, **kwargs):
        assert cmd[0] == install.home / f"bin/proot-{proot}-4_8_0"
        return SimpleNamespace(returncode=0, stdout="Seccomp_filters: 0", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    mode, reasons = native_launcher.probe_mode(install.home, install.data)
    assert mode == "P2"
    assert "P1 失败" in reasons[0]


def test_official_runtime_uses_shared_mirrors_and_rechecks_digest(install, monkeypatch):
    install.stage.mkdir(parents=True)
    monkeypatch.setattr(upgrade, "check_idle", lambda home: None)
    digest = "a" * 64
    name = f"llmpod-runtime-{digest}-linux-{upgrade.runtime_arch()}.tar.gz"

    def run(command, *, env, check):
        helper = Path(upgrade.__file__).with_name("runtime_download.sh")
        assert command == ["bash", helper, name, digest, install.stage / name]
        assert helper.is_file() and env["LLMPOD_NODE_RELEASE_CA"] == "custom.pem" and check
        command[-1].write_bytes(b"invalid")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="校验失败"):
        upgrade.stage_runtime(install, digest, "https://llmpod.ai/src/download/node/", "custom.pem")


@pytest.mark.parametrize("corrupt", [True, False])
def test_official_source_uses_origin_digest_before_unpacking(install, monkeypatch, corrupt):
    payload = archive(NEW)
    digest = hashlib.sha256(payload).hexdigest()
    name = f"llmpod-node-{NEW}-src.tar.gz"

    def handle(request):
        assert str(request.url) == f"{upgrade.OFFICIAL_RELEASE_URL}/{name}.sha256"
        return httpx.Response(200, content=f"{digest}  {name}\n".encode())

    def download(command, *, env, check):
        helper = Path(upgrade.__file__).with_name("source_download.sh")
        assert command == ["bash", helper, name, digest, install.stage / name]
        assert helper.is_file() and check
        command[-1].write_bytes(archive(OLD) if corrupt else payload)

    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(upgrade.httpx, "Client", lambda **kwargs: client)
    monkeypatch.setattr(subprocess, "run", download)
    args = (install, NEW, upgrade.OFFICIAL_RELEASE_URL + "/", "")
    if corrupt:
        with pytest.raises(ValueError, match="源码包校验失败"):
            upgrade.stage_release(*args)
        assert not (install.stage / "src").exists()
    else:
        upgrade.stage_release(*args)
        assert (install.stage / "src/VERSION").read_text() == NEW
