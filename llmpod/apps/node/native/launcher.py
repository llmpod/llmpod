"""Installed as bin/launcher.py outside the replaceable src tree.

Run in the foreground or detach once for interactive installs. Only use the stdlib until recovery
has finished. exec replaces this same process, keeping its PID and file lock.
"""

from __future__ import annotations

from contextlib import closing
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import traceback
import tempfile
import time


def _load_state():
    path = Path(__file__).resolve().with_name("native_state.py")
    spec = importlib.util.spec_from_file_location("llmpod_native_state", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


if __package__:
    from . import state as _state
else:
    # 运行包独立启动时 src 可能正在恢复，只从 bin 读取原有的 native_state.py。
    _state = _load_state()
SWITCH = 75
_RENAME_EXCHANGE = 2
VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){2,3}(?:-(?:test|beta))?")


def _write(path: Path, value: str):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(value)
    tmp.replace(path)


def _filters(status):
    for line in status.splitlines():
        if line.startswith("Seccomp_filters:"):
            return int(line.split()[1])
    raise ValueError("内核未报告 Seccomp_filters")


def probe_mode(repo: Path, data: Path):
    arch = "arm64" if _state.runtime_arch() == "arm64" else "x86_64"
    proot = repo / f"bin/proot-{arch}-4_8_0"
    reasons = []
    with tempfile.TemporaryDirectory(dir=data) as folder:
        Path(folder, "probe").write_text("ok")
        for mode in ("P1", "P2"):
            env = os.environ.copy()
            env.pop("PROOT_NO_SECCOMP", None)
            if mode == "P2":
                env["PROOT_NO_SECCOMP"] = "1"
            try:
                output = subprocess.run(
                    [
                        proot,
                        "-r",
                        "/",
                        "-b",
                        f"{folder}:/tmp",
                        "/bin/sh",
                        "-c",
                        'test "$(cat /tmp/probe)" = ok && cat /proc/self/status',
                    ],
                    env=env,
                    capture_output=True,
                    timeout=8,
                    text=True,
                )
                if output.returncode:
                    raise ValueError(output.stderr.strip()[:250] or str(output.returncode))
                if mode == "P1" and _filters(output.stdout) <= _filters(Path("/proc/self/status").read_text()):
                    raise ValueError("seccomp 加速未启用")
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                reasons.append(f"{mode} 失败 {exc}")
                continue
            reasons.append(f"{mode} 通过")
            return mode, reasons
    raise SystemExit("，".join(reasons) + "。请检查平台进程跟踪权限及镜像目录执行权限。")


def _exchange(a, b):
    # Linux renameat2 keeps both launchers executable across a power loss.
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), _RENAME_EXCHANGE):
        raise OSError(ctypes.get_errno(), f"无法原子交换 {a} 和 {b}")


def guard(install, fd):
    record = install.data / "guardian.json"
    expected = install.stop_message(os.getpid())
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    retries = failures = 0
    reason = ""
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
        if install.control.is_socket():
            install.control.unlink()
        control.bind(str(install.control))
        control.settimeout(0.25)

        def poll():
            try:
                if control.recv(128) == expected and not (install.pending.exists() or install.request.exists()):
                    stop()
            except TimeoutError:
                pass

        try:
            while not stopping:
                started = time.monotonic()
                child = subprocess.Popen(
                    [sys.executable, "-I", "-B", __file__, "worker", str(fd), str(os.getpid())], pass_fds=(fd,)
                )

                def report(pid, delay=0):
                    _state.save_guardian(
                        record,
                        _state.GuardianState(
                            guardian=os.getpid(),
                            pid=pid,
                            retries=retries,
                            reason=reason,
                            retry_at=time.time() + delay if delay else None,
                        ),
                    )

                report(child.pid)
                while child.poll() is None:
                    poll()
                    if stopping:
                        child.terminate()
                        child.wait()
                        break
                code = child.returncode
                reason = f"退出码 {code}" if code >= 0 else f"信号 {-code}"
                if stopping or code in (0, 78) or (install.data / "decommissioned").exists():
                    report(None)
                    print(f"Node 已停止，{reason}", flush=True)
                    return
                if time.monotonic() - started >= 600:
                    failures = 0
                delay = (3, 5, 10, 30, 60)[min(failures, 4)]
                failures += 1
                retries += 1
                report(None, delay)
                print(f"Node 意外退出，{reason}，{delay} 秒后重试，累计 {retries} 次", flush=True)
                deadline = time.monotonic() + delay
                while not stopping and time.monotonic() < deadline:
                    poll()
        finally:
            install.control.unlink(missing_ok=True)


class Installation:
    def __init__(self, home: Path):
        self.home = home
        self.src = home / "src"
        self.stage = home / "tmp" / "upgrade"
        self.backup = self.stage / "previous"
        self.data = home / "data"
        self.lock = self.data / "launcher.lock"
        # The shell sets cwd to LLMPOD_HOME. Keep AF_UNIX paths short even
        # on platforms with deeply nested persistent volume paths.
        self.control = Path("data/node.sock")
        self.request = self.data / "upgrade-request.json"
        self.pending = self.data / "upgrade-pending.json"
        self.result = self.data / "upgrade-result.json"
        self.snapshot = self.data / "upgrade-snapshot.db"
        self.db = self.data / "node_tasks.db"

    @staticmethod
    def start_ticks(pid: int) -> int:
        return int(Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()[19])

    @classmethod
    def stop_message(cls, pid: int, start: int | None = None) -> bytes:
        if start is None:
            start = cls.start_ticks(pid)
        return f"stop {pid} {start}".encode()

    def record(self, fd: int, pid: int, background: bool):
        # The lock, not its contents, determines liveness. The same file
        # description and process survive every exec during an upgrade.
        record = dict(pid=pid, start=self.start_ticks(pid), fd=fd, background=background)
        size = os.pwrite(fd, json.dumps(record).encode() + b"\n", 0)
        os.ftruncate(fd, size)

    def prepare(self):
        for key in ("HOME", "UDOCKER_DIR", "LLMPOD_MODEL_STORE_DIR"):
            Path(os.environ[key]).mkdir(parents=True, exist_ok=True)
        repo = Path(os.environ["UDOCKER_DIR"])
        version = repo / "lib/VERSION"
        if not version.is_file() or not version.stat().st_size:
            subprocess.run([os.environ["LLMPOD_UDOCKER_EXECUTABLE"], "install"], check=True)

        if not os.environ.get("LLMPOD_UDOCKER_EXEC_MODE"):
            path = self.data / "proot.json"
            if os.environ.pop("LLMPOD_REPROBE", "") or not path.exists():
                mode, results = probe_mode(repo, self.data)
                _state.save_proot(path, _state.ProotState(mode=mode, results=list(results)))
            os.environ["LLMPOD_UDOCKER_EXEC_MODE"] = _state.load_proot(path).mode
            os.environ["LLMPOD_AUTO_PROOT"] = "1"
            print("udocker 执行模式", os.environ["LLMPOD_UDOCKER_EXEC_MODE"], flush=True)

    def blocked(self, node_id, version):
        path = self.data / "upgrade-rollbacks.json"
        return _state.RollbackRecord(node_id, version) in _state.load_rollbacks(path)

    @property
    def runtime_id(self):
        return (self.home / "runtime/ID").read_text().strip()

    def propose(self, version: str, node_id: str):
        if os.environ.get("LLMPOD_NATIVE_LAUNCHER"):
            self.check_programs()
        previous = (self.src / "VERSION").read_text().strip()
        if not node_id or not VERSION.fullmatch(version) or not VERSION.fullmatch(previous):
            raise ValueError("无效的版本号或缺少节点身份")
        if previous == version or self.pending.exists() or self.request.exists():
            raise ValueError("版本已安装或切换正在进行")
        info = dict(previous=previous, target_version=version, node_id=node_id)
        if (self.stage / "runtime").is_dir():
            info["swaps"] = {
                name: (self.home / name).stat().st_ino for name in ("runtime", "bin") if (self.stage / name).is_dir()
            }
        _write(self.request, json.dumps(info))

    def check_programs(self):
        from llmpod.apps.node.native.cli import ENTRY_PROGRAMS, check_program_paths

        names = ["src", "runtime"]
        if not (self.home / "bin/.dedicated").exists():
            names.append("bin")
        try:
            check_program_paths(self.home, names)
        except SystemExit as error:
            raise ValueError(str(error)) from error
        for folder, allowed in {
            "src": {"VERSION", "RUNTIME", "RUNTIME.arm64", "llmpod", ".lock"},
            "runtime": {"python", "tools", "NOTICES", "BUILD", "ID"} | ({"bin"} if "bin" not in names else set()),
            "runtime/bin" if "bin" not in names else "bin": ENTRY_PROGRAMS,
        }.items():
            for path in (self.home / folder).iterdir():
                if path.name not in allowed and not (folder == "src" and path.match("llmpod-*.dist-info")):
                    raise ValueError(f"程序目录下存在非程序文件 {path}")

    def activate(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(self.snapshot)) as dest:
                source.backup(dest)
        # Persist the intention before either directory move. A reboot between
        # the moves still has bin/launcher.py and the complete previous src.
        self.request.replace(self.pending)
        for name in json.loads(self.pending.read_text()).get("swaps", {}):
            _exchange(self.stage / name, self.home / name)
        self.src.rename(self.backup)
        (self.stage / "src").rename(self.src)

    def registered(self, version: str, node_id: str, *, cleanup=True):
        if self.pending.exists():
            info = json.loads(self.pending.read_text())
            if (version, node_id) != (info["target_version"], info["node_id"]):
                raise ValueError("候选版本或节点身份不匹配")
            self.pending.replace(self.result)
            signal.alarm(0)
            if cleanup:
                self.cleanup()
        if self.result.exists():
            return json.loads(self.result.read_text())
        return None

    def cleanup(self):
        self.snapshot.unlink(missing_ok=True)
        if self.stage.exists():
            for key in ("UDOCKER_DIR", "LLMPOD_MODEL_STORE_DIR"):
                if key in os.environ and Path(os.environ[key]).resolve().is_relative_to(self.stage):
                    raise RuntimeError("数据目录位于升级暂存目录中，拒绝清理")
            shutil.rmtree(self.stage)

    def recover(self, reason: str):
        if self.pending.exists():
            info = json.loads(self.pending.read_text())
            for name, inode in info.get("swaps", {}).items():
                if (self.home / name).stat().st_ino != inode:
                    if (self.stage / name).stat().st_ino != inode:
                        raise RuntimeError(f"无法确认原目录 {name}")
                    _exchange(self.stage / name, self.home / name)
            if self.backup.exists():
                if self.src.exists():
                    self.src.rename(self.stage / "failed")
                self.backup.rename(self.src)
            if (self.src / "VERSION").read_text().strip() != info["previous"]:
                raise RuntimeError("缺少上一版本源码")
            tmp = self.data / "restored.db"
            shutil.copyfile(self.snapshot, tmp)
            for suffix in ("-wal", "-shm", "-journal"):
                Path(str(self.db) + suffix).unlink(missing_ok=True)
            tmp.replace(self.db)
            _write(self.data / "node_id", info["node_id"])
        elif self.request.exists():
            info = json.loads(self.request.read_text())
        else:
            info = None
        if info:
            if self.pending.exists():
                path = self.data / "upgrade-rollbacks.json"
                records = _state.load_rollbacks(path)
                record = _state.RollbackRecord(info["node_id"], info["target_version"])
                if record not in records:
                    records.append(record)
                    _state.save_rollbacks(path, records)
                info["rolled_back"] = True
            print("LLMPod Node rollback:", reason, file=sys.stderr, flush=True)
            _write(self.result, json.dumps(dict(info, detail=reason)))
            self.pending.unlink(missing_ok=True)
            self.request.unlink(missing_ok=True)
        self.cleanup()


def _is_config_error(exc: BaseException) -> bool:
    # 源码或运行环境可能处于恢复中，部分依赖无法导入时仍需保留原始异常。
    types: list[type[BaseException]] = []
    for module, name in (
        ("pydantic", "ValidationError"),
        ("pydantic_settings", "SettingsError"),
        ("llmpod.core.exceptions", "ConfigError"),
    ):
        try:
            types.append(getattr(__import__(module, fromlist=[name]), name))
        except (ImportError, AttributeError):
            continue
    return isinstance(exc, tuple(types))


def main():
    install = Installation(Path(os.environ["LLMPOD_HOME"]))
    mode = sys.argv[1] if len(sys.argv) > 1 else "boot"
    if mode == "worker" or (mode in {"trial", "restored", "failed", "timeout"} and os.getenv("LLMPOD_GUARDED")):
        # During a runtime upgrade the guardian may still run an older
        # launcher that only recorded its PID in the inherited lock.
        import ctypes

        guardian = int(sys.argv[3]) if len(sys.argv) > 3 else json.loads(install.lock.read_text())["pid"]
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0):  # PR_SET_PDEATHSIG
            print("无法绑定 Node 与守护进程的生命周期，请使用前台模式", file=sys.stderr)
            raise SystemExit(78)
        if os.getppid() != guardian:  # Guardian died before prctl.
            return
        os.environ["LLMPOD_GUARDED"] = "1"
    if mode == "cli":
        # Isolated Python excludes the script directory. Load only our bundled CLI.
        sys.path.insert(0, str(Path(__file__).parent))
        from native_cli import manage

        sys.exit(manage(install, sys.argv[2:]))
    if mode in {"boot", "start"}:
        fd = os.open(install.lock, os.O_RDWR | os.O_CREAT, 0o600)
    else:
        fd = int(sys.argv[2])
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        sys.exit("LLMPod Node is already running")

    if mode in {"boot", "start"}:
        install.prepare()
        if mode == "boot" or os.getpid() == 1:
            install.record(fd, os.getpid(), False)

    # Detach before importing the app. Hand the existing lock to the child so
    # two simultaneous starts cannot both succeed. PID 1 must stay alive.
    if mode == "start" and os.getpid() != 1:
        log = install.home / "logs" / "node.log"
        log.parent.mkdir(mode=0o700, exist_ok=True)
        with log.open("ab") as output:
            child = subprocess.Popen(
                [sys.executable, "-I", "-B", __file__, "background", str(fd)],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                pass_fds=(fd,),
            )
        install.record(fd, child.pid, True)
        os.close(fd)
        print(f"Node 已在后台启动，PID {child.pid}，日志 {log}。请在管理端确认上线。")
        return

    if mode == "background":
        return guard(install, fd)

    def restart(next_mode):
        signal.alarm(0)
        if next_mode in {"trial", "restored"} and os.environ.get("LLMPOD_AUTO_PROOT"):
            os.environ.pop("LLMPOD_UDOCKER_EXEC_MODE", None)
        os.set_inheritable(fd, True)
        os.execv(sys.executable, [sys.executable, "-I", "-B", __file__, next_mode, str(fd)])

    def timeout(signum, frame):
        if install.pending.exists():
            restart("timeout")

    # A candidate may have opened SQLite or partially imported the new code.
    # Always exec a clean interpreter before recovering its files.
    os.set_inheritable(fd, False)
    # Linux PID 1 ignores SIGTERM without an explicit handler. A stopped
    # container recovers any pending transaction on its next platform start.
    if os.getpid() == 1:
        signal.signal(signal.SIGTERM, lambda signum, frame: os._exit(128 + signum))
    if mode == "trial":
        signal.signal(signal.SIGALRM, timeout)
        signal.alarm(60)
    else:
        was_pending = install.pending.exists()
        reason = {"timeout": "registration timed out", "failed": "candidate exited before registration"}
        install.recover(reason.get(mode, "upgrade interrupted before registration"))
        if was_pending:
            restart("restored")  # re-read the src .pth path after a mid-rename crash

    if mode in {"trial", "restored"}:
        try:
            if mode == "restored" or json.loads(install.pending.read_text()).get("swaps"):
                os.environ["LLMPOD_REPROBE"] = "1"
            install.prepare()
        except BaseException:
            if install.pending.exists():
                restart("failed")
            raise
    os.environ["LLMPOD_NATIVE_LAUNCHER"] = "1"
    try:
        import asyncio
        from llmpod.apps.node.app import main as node_main, run

        async def serve():
            loop = asyncio.get_running_loop()
            task = asyncio.current_task()
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            if os.environ.get("LLMPOD_GUARDED"):
                try:
                    await node_main()
                except asyncio.CancelledError:
                    print("Node 已停止", flush=True)
                return
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
                # Only the lock holder can replace a stale socket. The shell's
                # umask 077 restricts control to the installation user.
                if install.control.is_socket():
                    install.control.unlink()
                control.bind(str(install.control))
                expected = install.stop_message(os.getpid())

                def receive():
                    if control.recv(128) == expected and not (install.pending.exists() or install.request.exists()):
                        loop.remove_reader(control)
                        task.cancel()

                loop.add_reader(control, receive)
                try:
                    await node_main()
                except asyncio.CancelledError:
                    print("Node 已停止", flush=True)
                finally:
                    loop.remove_reader(control)
                    install.control.unlink(missing_ok=True)

        run(serve)
    except SystemExit as exc:
        if exc.code == SWITCH and install.request.exists() and not install.pending.exists():
            try:
                install.activate()
                restart("trial")
            except Exception as error:
                install.recover(f"activation failed: {error}")
                restart("restored")
        if not install.pending.exists():
            raise
    except BaseException as exc:
        if not install.pending.exists() and _is_config_error(exc):
            print("Node 配置错误，请检查 .env 后重新启动", file=sys.stderr)
            if type(exc).__name__ == "ConfigError":
                print(str(exc), file=sys.stderr)
            raise SystemExit(78) from None
        if not install.pending.exists():
            raise
        traceback.print_exc()
    if install.pending.exists():
        restart("failed")


if __name__ == "__main__":
    main()
