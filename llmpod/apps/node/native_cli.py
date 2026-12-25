"""Local controls shipped next to launcher.py, also usable during src recovery."""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import time


def _load_state():
    path = Path(__file__).resolve().with_name("native_state.py")
    spec = importlib.util.spec_from_file_location("llmpod_native_state", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_state = _load_state()


def _arguments(argv):
    parser = argparse.ArgumentParser(
        prog="llmpod-node",
        description="管理本机 udocker 节点。无参数时前台运行，可交给外部进程管理器。",
    )
    parser.add_argument("-V", "--version", action="store_true", help="显示安装版本")
    commands = parser.add_subparsers(dest="command", metavar="命令")
    commands.add_parser("start", help="后台启动，作为 PID 1 时保持前台")
    commands.add_parser("stop", help="停止 Node，保留独立推理进程")
    commands.add_parser("restart", help="重启后台 Node")
    commands.add_parser("status", help="查看本地进程状态")
    logs = commands.add_parser("logs", help="查看后台日志")
    logs.add_argument("-n", "--lines", type=int, default=100, help="显示最后 N 行，默认 100")
    logs.add_argument("-f", "--follow", action="store_true", help="持续跟踪日志")
    commands.add_parser("doctor", help="检查本机安装、配置和设备权限")
    commands.add_parser("version", help="显示安装版本")
    remove = commands.add_parser("uninstall", allow_abbrev=False, help="卸载程序，保留配置、身份、模型、镜像和日志")
    remove.add_argument("--yes", "-y", action="store_true", help="跳过交互确认")
    args = parser.parse_args(argv)
    if args.version:
        if args.command:
            parser.error("--version 请单独使用")
        args.command = "version"
    if args.command == "logs" and args.lines < 0:
        parser.error("日志行数不能为负数")
    return args


def _idle(lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _owner(install, lock):
    # An installer may hold the same lock. Stale metadata alone must never
    # authorize a stop, even when Linux has already reused the PID.
    try:
        record = json.loads(lock.readline(512))
        pid, fd = int(record["pid"]), int(record["fd"])
        proc = Path(f"/proc/{pid}")
        if (
            pid > 0
            and proc.stat().st_uid == os.geteuid()
            and record["start"] == install.start_ticks(pid)
            and (proc / "fd" / str(fd)).samefile(install.lock)
            and (proc / "cmdline").read_bytes().split(b"\0")[3] == os.fsencode(Path(__file__).with_name("launcher.py"))
        ):
            return pid, record["background"], record["start"]
    except (KeyError, IndexError, OSError, ValueError, TypeError):
        pass
    raise SystemExit("节点正在安装、启动或无法核实持锁进程，请稍后重试。")


def _transition(install):
    return install.request.exists() or install.pending.exists() or (install.home / "tmp/install/pending").exists()


def _control(install, lock, command):
    if _idle(lock):
        if command == "status":
            print("Node 已停止" + ("，有未完成的升级或安装" if _transition(install) else ""))
            previous = _state.load_guardian(install.data / "guardian.json")
            if previous is not None:
                print("上次后台运行重启次数", previous.retries, "最近退出", previous.reason or "未知")
            return 3
        if command == "stop":
            print("Node 已停止")
            return 0
    else:
        pid, background, start = _owner(install, lock)
        if command == "status":
            mode = "后台" if background else "前台"
            state = install.data / "guardian.json"
            if background:
                value = _state.load_guardian(state)
                if value is None or value.guardian != pid:
                    value = _state.GuardianState()
                print(f"守护进程运行中，PID {pid}，目录 {install.home}")
                print(
                    "Node",
                    value.pid or "等待启动",
                    "重启次数",
                    value.retries,
                    "最近退出",
                    value.reason or "无",
                )
            else:
                print(f"Node {mode}运行中，PID {pid}，目录 {install.home}")
            if _transition(install):
                print("正在切换版本")
            return 0
        if pid == 1 or (command == "restart" and not background):
            raise SystemExit("请由容器平台或原前台进程管理器执行此操作。")
        deadline = time.monotonic() + 15
        sent = False
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as control:
            control.setblocking(False)
            while not _idle(lock):
                if _transition(install):
                    raise SystemExit("节点正在切换版本，请稍后重试。")
                if time.monotonic() >= deadline:
                    raise SystemExit("等待 Node 停止超时，请检查日志。未强制终止进程。")
                if not sent:
                    try:
                        control.sendto(f"stop {pid} {start}".encode(), str(install.control))
                        sent = True
                    except (FileNotFoundError, ConnectionRefusedError):
                        pass  # Node is still importing the application.
                time.sleep(0.05)
        print(f"Node 已停止，PID {pid}", flush=True)
    if command == "restart":
        # Close-on-exec releases the lock. The normal startup path then
        # rechecks it and re-applies the original runtime environment.
        os.execl(install.home / "bin/llmpod-node", "llmpod-node", "start")
    return 0


def _doctor(install):
    errors = []
    path = install.data / "proot.json"
    if path.exists():
        probe = _state.load_proot(path)
        print("最近一次执行模式检测", *probe.results)
        os.environ.setdefault("LLMPOD_UDOCKER_EXEC_MODE", probe.mode)

    def check(name, ok):
        print(f"[{'OK' if ok else '失败'}] {name}")
        if not ok:
            errors.append(name)

    home = install.home
    print(
        f"{home} · UID {os.geteuid()} · Python {sys.version.split()[0]} · udocker {os.environ.get('LLMPOD_UDOCKER_EXEC_MODE', 'auto')}"
    )
    try:
        import llmpod
        import udocker
        from llmpod.config.settings import settings

        check(
            "Node 和 udocker 可加载",
            udocker is not None and llmpod.__version__ == (install.src / "VERSION").read_text().strip(),
        )
        check("运行环境与源码匹配", install.runtime_id == _state.required_runtime(install.src))
        token = install.data / "node_token"
        check(
            "管理端地址、集群和节点凭据",
            settings.node_manager_url
            and settings.node_cluster_id
            and (settings.node_token or (token.is_file() and token.stat().st_size)),
        )
    except Exception:
        # Settings validation errors may include secret values.
        check("加载程序和配置，请检查 src、runtime 和 .env", False)
    check("配置文件权限", (home / ".env").is_file() and not (home / ".env").stat().st_mode & 0o077)
    check("udocker 可执行", os.access(os.environ["LLMPOD_UDOCKER_EXECUTABLE"], os.X_OK))
    engine = Path(os.environ["UDOCKER_DIR"]) / "lib/VERSION"
    check("udocker 引擎已安装", engine.is_file() and engine.stat().st_size)
    for path in [home, install.data, Path(os.environ["UDOCKER_DIR"]), home / "logs", home / "tmp"]:
        check(f"可读写 {path}", path.is_dir() and os.access(path, os.R_OK | os.W_OK | os.X_OK))
    models = Path(os.environ["LLMPOD_MODEL_STORE_DIR"])
    check(f"模型可读 {models}", models.is_dir() and os.access(models, os.R_OK | os.X_OK))
    check("没有未完成的版本切换", not _transition(install))
    patterns = ("nvidia[0-9]*", "nvidiactl", "nvidia-uvm", "kfd", "dri/renderD*", "davinci[0-9]*")
    devices = [p for pattern in patterns for p in Path("/dev").glob(pattern) if p.is_char_device()]
    if not devices:
        print("[提示] 未发现 GPU 设备，未验证 GPU 推理能力")
    for device in devices:
        check(f"设备权限 {device}", os.access(device, os.R_OK | os.W_OK))
    return int(bool(errors))


def _check_program_paths(home, names):
    programs = [home / name for name in names]
    if home == Path("/") or any(path.is_symlink() or not path.is_dir() for path in programs):
        raise SystemExit("安装目录无效，取消卸载。")
    # rmtree would descend into bind mounts, including same-device ones.
    protected = [Path(os.environ["LLMPOD_MODEL_STORE_DIR"]).resolve()]
    protected.append(Path(os.environ.get("UDOCKER_DIR", home / "udocker")).resolve())
    for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines():
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
        protected.append(Path(mount))
    if any(path.is_relative_to(program) for program in programs for path in protected):
        raise SystemExit("程序目录下有挂载点或模型目录，取消卸载。")


def _uninstall(install, lock, confirmed):
    if not _idle(lock):
        raise SystemExit("请先停止全部推理，再执行 llmpod-node stop。")
    if _transition(install):
        raise SystemExit("请先完成节点升级或安装恢复。")
    home = install.home
    names = ["src", "runtime"]
    if not (home / "bin/.dedicated").is_file():
        if {p.name for p in (home / "bin").iterdir()} != {
            "llmpod-node",
            "launcher.py",
            "native_cli.py",
            "native_state.py",
        }:
            raise SystemExit("bin 中有其他文件，请移出后重试。")
        names.append("bin")
    _check_program_paths(home, names)
    if install.runtime_id != _state.required_runtime(install.src):
        raise SystemExit("运行环境与源码不匹配，取消卸载。")
    try:
        from llmpod.apps.node.deployers.udocker import _Run, _running

        workloads = Path(os.environ["UDOCKER_DIR"]) / ".llmpod/workloads"
        if workloads.exists():
            for directory in workloads.iterdir():
                path = directory / "run.json"
                if path.exists() and _running(_Run.model_validate_json(path.read_bytes())):
                    raise SystemExit("仍有托管推理进程，请先停止全部推理。")
    except Exception:
        raise SystemExit("无法核实推理实例状态，取消卸载。") from None
    print(f"将卸载 {home} 中的程序，保留 .env、data、models、udocker 和 logs。请确认手动推理已停止。")
    if not confirmed:
        if not sys.stdin.isatty():
            raise SystemExit("非交互卸载需要 --yes。")
        if input("确认卸载？[y/N] ").lower() not in ("y", "yes"):
            raise SystemExit("已取消卸载。")
    _remove_programs(home, names)
    print("Node 已卸载。使用原账号和原目录重新执行添加节点命令即可复用数据。")


def _remove_programs(home, names):
    # Reuse the offline installer's interrupted-rename recovery protocol.
    stage = home / "tmp/install"
    stage.mkdir(mode=0o700)
    (stage / ".llmpod").touch()
    (stage / "old").mkdir()
    pending = stage / "pending"
    pending.touch()
    for name in names:
        (home / name).rename(stage / "old" / name)
    pending.unlink()
    shutil.rmtree(stage)
    if "bin" in names:
        # 用户可能已经把命令切到了另一套安装，不能跟随链接删除目标。
        for directory in (".local/bin", "bin"):
            link = Path.home() / directory / "llmpod-node"
            try:
                if link.is_symlink() and link.readlink() == home / "bin/llmpod-node":
                    link.unlink()
            except OSError as exc:
                print(f"无法清理命令链接 {link}，请手动检查：{exc}", file=sys.stderr)
    return 0


def manage(install, argv):
    args = _arguments(argv)
    try:
        if args.command == "version":
            print("LLMPod Node", (install.src / "VERSION").read_text().strip())
            print("runtime", install.runtime_id)
            return 0
        if args.command == "logs":
            log = install.home / "logs/node.log"
            if not log.is_file():
                raise SystemExit("暂无后台日志，前台运行请查看终端或进程管理器。")
            os.execvp("tail", ["tail", "-n", str(args.lines), *(["-f"] if args.follow else []), "--", str(log)])
        if args.command == "doctor":
            return _doctor(install)
        with install.lock.open("rb") as lock:
            if args.command == "uninstall":
                return _uninstall(install, lock, args.yes)
            return _control(install, lock, args.command)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"操作失败，{exc}") from None
