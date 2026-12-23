"""Installed as bin/launcher.py outside the replaceable src tree.

Run in the foreground or detach once for interactive installs. Only use the stdlib until recovery
has finished. exec replaces this same process, keeping its PID and file lock.
"""

from __future__ import annotations

from contextlib import closing
import fcntl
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

SWITCH = 75
VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){2,3}(?:-beta)?")


def _write(path: Path, value: str):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(value)
    tmp.replace(path)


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

    def record(self, fd: int, pid: int, background: bool):
        # The lock, not its contents, determines liveness. The same file
        # description and process survive every exec during an upgrade.
        record = dict(pid=pid, start=self.start_ticks(pid), fd=fd, background=background)
        size = os.pwrite(fd, json.dumps(record).encode() + b"\n", 0)
        os.ftruncate(fd, size)

    def prepare(self):
        for key in ("HOME", "UDOCKER_DIR", "LLMPOD_MODEL_STORE_DIR"):
            Path(os.environ[key]).mkdir(parents=True, exist_ok=True)
        version = self.home / "udocker/lib/VERSION"
        if not version.is_file() or not version.stat().st_size:
            subprocess.run([os.environ["LLMPOD_UDOCKER_EXECUTABLE"], "install"], check=True)

    @property
    def runtime_id(self):
        return (self.home / "runtime/ID").read_text().strip()

    def propose(self, version: str, node_id: str):
        previous = (self.src / "VERSION").read_text().strip()
        if not node_id or not VERSION.fullmatch(version) or not VERSION.fullmatch(previous):
            raise ValueError("invalid release or missing node identity")
        if previous == version or self.pending.exists() or self.request.exists():
            raise ValueError("release already installed or switch in progress")
        _write(self.request, json.dumps(dict(previous=previous, target_version=version, node_id=node_id)))

    def activate(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(self.snapshot)) as dest:
                source.backup(dest)
        # Persist the intention before either directory move. A reboot between
        # the moves still has bin/launcher.py and the complete previous src.
        self.request.replace(self.pending)
        self.src.rename(self.backup)
        (self.stage / "src").rename(self.src)

    def registered(self, version: str, node_id: str):
        if self.pending.exists():
            info = json.loads(self.pending.read_text())
            if (version, node_id) != (info["target_version"], info["node_id"]):
                raise ValueError("candidate version or node identity mismatch")
            self.pending.replace(self.result)
            signal.alarm(0)
            self.cleanup()
        if self.result.exists():
            return json.loads(self.result.read_text())
        return None

    def cleanup(self):
        self.snapshot.unlink(missing_ok=True)
        if self.stage.exists():
            shutil.rmtree(self.stage)

    def recover(self, reason: str):
        if self.pending.exists():
            info = json.loads(self.pending.read_text())
            if self.backup.exists():
                if self.src.exists():
                    self.src.rename(self.stage / "failed")
                self.backup.rename(self.src)
            if (self.src / "VERSION").read_text().strip() != info["previous"]:
                raise RuntimeError("missing previous node source")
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
            print("LLMPod Node rollback:", reason, file=sys.stderr, flush=True)
            _write(self.result, json.dumps(dict(info, detail=reason)))
            self.pending.unlink(missing_ok=True)
            self.request.unlink(missing_ok=True)
        self.cleanup()


def main():
    install = Installation(Path(os.environ["LLMPOD_HOME"]))
    mode = sys.argv[1] if len(sys.argv) > 1 else "boot"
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

    def restart(next_mode):
        signal.alarm(0)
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

    os.environ["LLMPOD_NATIVE_LAUNCHER"] = "1"
    try:
        import asyncio
        from llmpod.apps.node.app import main as node_main, run

        async def serve():
            loop = asyncio.get_running_loop()
            task = asyncio.current_task()
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
                # Only the lock holder can replace a stale socket. The shell's
                # umask 077 restricts control to the installation user.
                if install.control.is_socket():
                    install.control.unlink()
                control.bind(str(install.control))
                expected = f"stop {os.getpid()} {install.start_ticks(os.getpid())}".encode()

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
    except BaseException:
        if not install.pending.exists():
            raise
        traceback.print_exc()
    if install.pending.exists():
        restart("failed")


if __name__ == "__main__":
    main()
