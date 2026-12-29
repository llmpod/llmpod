"""Packaged Node update protocol, including rollback across process restarts."""

import fcntl
import hashlib
import io
import os
from pathlib import Path
import platform
import subprocess
import tarfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest

import llmpod
from llmpod.apps.node import native_upgrade as upgrade
from llmpod.apps.node import native_cli, native_launcher, native_retire

from _native_installation import NEW, OLD, make_installation


@pytest.fixture
def install(tmp_path):
    return make_installation(tmp_path)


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
    mountinfo = install.data / "mountinfo"
    mountinfo.write_text(f"1 2 0:3 / {mount} rw - tmpfs tmpfs rw")
    monkeypatch.setattr(native_cli, "_MOUNTINFO", mountinfo)
    with pytest.raises(SystemExit, match="挂载点"):
        native_cli.check_program_paths(install.home, ["src", "runtime"])


def test_guard_only_obeys_current_process_stop_message(install, monkeypatch):
    install.control = install.data / "node.sock"
    control = MagicMock()
    control.__enter__.return_value = control
    pid = os.getpid()
    control.recv.side_effect = [install.stop_message(pid, 0), install.stop_message(pid, install.start_ticks(pid))]
    monkeypatch.setattr(native_launcher, "socket", SimpleNamespace(socket=lambda *_: control, AF_UNIX=1, SOCK_DGRAM=2))
    monkeypatch.setattr(native_launcher, "signal", SimpleNamespace(signal=Mock(), SIGTERM=15))
    child = Mock(pid=123, returncode=0)
    child.poll.return_value = None
    monkeypatch.setattr(native_launcher, "subprocess", SimpleNamespace(Popen=Mock(return_value=child)))

    native_launcher.guard(install, 4)
    assert control.recv.call_count == 2
    child.terminate.assert_called_once()
    child.wait.assert_called_once()
    assert native_cli._state.load_guardian(install.data / "guardian.json").pid is None


def test_retire_preflight_explains_unsafe_paths(install, monkeypatch):
    monkeypatch.setattr(native_retire, "os", SimpleNamespace(geteuid=lambda: 0))
    with pytest.raises(RuntimeError, match="普通账号"):
        native_retire.check_installation(install)
    monkeypatch.setattr(
        native_retire,
        "os",
        SimpleNamespace(geteuid=lambda: 1234, path=os.path, access=os.access, W_OK=os.W_OK, X_OK=os.X_OK),
    )
    (install.home / "tmp/install").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="tmp/install"):
        native_retire.check_installation(install)
    (install.home / "tmp/install").rmdir()
    install.src.rename(install.home / "other")
    install.src.symlink_to(install.home / "other")
    with pytest.raises(RuntimeError, match="软链接.*src"):
        native_retire.check_installation(install)


def test_retire_keeps_user_settings_and_data_but_removes_credentials(install, monkeypatch):
    monkeypatch.setenv("HOME", str(install.home / "user"))
    monkeypatch.setattr(native_retire, "check_installation", Mock())
    (install.home / "bin").mkdir()
    (install.home / "tmp").mkdir()
    install.db.write_bytes(b"preserve")
    (install.data / "node_token").write_text("token")
    config = install.home / ".env"
    config.write_text(
        "LLMPOD_NODE_ID=a\nexport LLMPOD_NODE_TOKEN=b\nLLMPOD_NODE_BOOTSTRAP_TOKEN=c\nLLMPOD_NODE_IP=10.1.2.3\n"
    )
    native_retire.uninstall_programs(install)
    native_retire.check_installation.assert_called_once_with(install)
    assert config.read_text() == "LLMPOD_NODE_IP=10.1.2.3\n"
    assert install.db.read_bytes() == b"preserve"
    assert not (install.data / "node_token").exists()
    assert not install.src.exists()
    assert not (install.home / "runtime").exists()


@pytest.mark.parametrize("command", ["shared", "proot", "udocker", "unrelated"])
def test_idle_checks_foreign_user_command_without_reading_unrelated_environ(install, monkeypatch, command):
    proc_root = install.home / "proc"
    proc = proc_root / "987654"
    proc.mkdir(parents=True)
    monkeypatch.setattr(upgrade, "_PROC", proc_root)
    monkeypatch.setattr(
        upgrade,
        "os",
        SimpleNamespace(environ={}, getpid=os.getpid, geteuid=lambda: os.geteuid() + 1, fsencode=os.fsencode),
    )
    args = {
        "shared": f"python\0{install.home}/udocker/containers/123/ROOT/main.py",
        "proot": "/tools/proot-x86_64\0-r\0ROOT",
        "udocker": "python\0/opt/udocker\0run\0engine",
        "unrelated": "/usr/bin/systemd",
    }
    (proc / "cmdline").write_bytes(args[command].encode())
    (proc / "environ").mkdir()  # 若读取将抛出 IsADirectoryError
    if command == "unrelated":
        upgrade.check_idle(install.home)
    else:
        with pytest.raises(RuntimeError, match="停止"):
            upgrade.check_idle(install.home)


@pytest.mark.parametrize("state", [b"Z", b"X", b"S", None])
def test_idle_excludes_only_exited_processes_when_environ_denied(install, monkeypatch, state):
    proc = MagicMock()
    proc.name = "987654"
    proc.stat.return_value.st_uid = os.geteuid()
    stat = Mock()
    if state is None:
        stat.read_bytes.side_effect = PermissionError
    else:
        stat.read_bytes.return_value = b"987654 (old) launcher) " + state + b" 1 2 3"
    files = {
        "cmdline": Mock(read_bytes=Mock(return_value=b"")),
        "environ": Mock(read_bytes=Mock(side_effect=PermissionError)),
        "stat": stat,
    }
    proc.__truediv__.side_effect = files.__getitem__
    monkeypatch.setattr(upgrade, "_PROC", Mock(iterdir=lambda: [proc]))
    monkeypatch.delenv("UDOCKER_DIR", raising=False)
    if state in (b"Z", b"X"):
        upgrade.check_idle(install.home)
    else:
        with pytest.raises(RuntimeError, match="访问权限"):
            upgrade.check_idle(install.home)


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
    preload = "/lib/aarch64-linux-gnu/libgomp.so.1"
    monkeypatch.setenv("LD_PRELOAD", preload)
    digest = "a" * 64
    name = f"llmpod-runtime-{digest}-linux-{upgrade.runtime_arch()}.tar.gz"

    def run(command, *, env, check):
        helper = Path(upgrade.__file__).with_name("runtime_download.sh")
        assert command == ["bash", helper, name, digest, install.stage / name]
        assert helper.is_file() and env["LLMPOD_NODE_RELEASE_CA"] == "custom.pem" and check
        assert "LD_PRELOAD" not in env
        command[-1].write_bytes(b"invalid")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="校验失败"):
        upgrade.stage_runtime(install, digest, "https://llmpod.ai/src/download/node/", "custom.pem")
    assert os.environ["LD_PRELOAD"] == preload


@pytest.mark.parametrize("corrupt", [True, False])
def test_official_source_uses_origin_digest_before_unpacking(install, monkeypatch, corrupt):
    preload = "/opt/trace.so:libgomp.so.1 /other/libgomp.so.backup"
    monkeypatch.setenv("LD_PRELOAD", preload)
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
        assert env["LD_PRELOAD"] == "/opt/trace.so:/other/libgomp.so.backup"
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
    assert os.environ["LD_PRELOAD"] == preload
