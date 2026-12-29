"""Web 注销时由持有 launcher.lock 的普通用户进程卸载本节点程序。"""

from __future__ import annotations

import asyncio
from contextlib import closing
import errno
import logging
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import tempfile
from typing import TYPE_CHECKING

from llmpod.apps.node.native_cli import remove_programs
from llmpod.apps.node.native_launcher import Installation
from llmpod.apps.node.native_state import required_runtime
from llmpod.config.settings import settings
from llmpod.core.node_cleanup import NodeCleanup, NodeCleanupReport

if TYPE_CHECKING:
    from llmpod.apps.node.deployers.udocker import UDockerDeployer

log = logging.getLogger(__name__)
_MOUNTINFO = Path("/proc/self/mountinfo")


def check_installation(install: Installation) -> None:
    home = install.home
    uid = os.geteuid()
    if uid == 0:
        raise RuntimeError("请使用安装 udocker 节点的普通账号执行卸载")
    if home == Path("/") or home.resolve() != home:
        raise RuntimeError(f"安装路径无效或包含软链接 {home}")
    if not os.access(home, os.W_OK | os.X_OK):
        raise RuntimeError(f"缺少安装目录的写入或执行权限 {home}")
    if os.path.lexists(home / "tmp/install"):
        raise RuntimeError(f"存在未完成的安装或卸载 {home / 'tmp/install'}")
    for name in ("src", "runtime", "data", "tmp", "bin", ".env"):
        path = home / name
        if path.is_symlink():
            raise RuntimeError(f"安装路径不能为软链接 {path}")
        if name != "bin" and path.stat().st_uid != uid:
            raise RuntimeError(f"安装文件不属于当前账号 {path}")
    for name in ("src/llmpod/apps/node/app.py", "runtime/python/bin/python3", ".env"):
        if not (home / name).is_file():
            raise RuntimeError(f"缺少安装文件 {home / name}")
    runtime_id = install.runtime_id
    if not re.fullmatch("[0-9a-f]{64}", runtime_id) or runtime_id != required_runtime(install.src):
        raise RuntimeError(f"运行环境标识无效或与源码不匹配 {home / 'runtime/ID'}")
    install.check_programs()


def _has_mount(root: Path) -> bool:
    # is_mount 无法识别同设备上的 bind 挂载。
    for line in _MOUNTINFO.read_text(errors="surrogateescape").splitlines():
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
        if Path(mount).is_relative_to(root):
            return True
    return False


def _check_cache(home: Path, root: Path, configured: Path, repo: Path) -> None:
    """外部目录、独立挂载、存在其他实例或未完成创建的仓库一律保留。"""
    from llmpod.apps.node.native_upgrade import check_idle

    if configured != root or root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("数据目录并非本安装的专用目录")
    if root.stat().st_uid != os.geteuid():
        raise ValueError("数据目录不属于当前用户")
    if _has_mount(root):
        raise ValueError("数据目录中存在挂载点")
    containers = repo / "containers"
    if containers.is_symlink() or (containers.exists() and any(containers.iterdir())):
        raise ValueError("仍有其他实例")
    if any((repo / ".llmpod/tmp").glob("create-*")):
        raise ValueError("仍有实例正在创建")
    check_idle(home)


async def cleanup_downloads(
    install: Installation, deployer: UDockerDeployer, cleanup: NodeCleanup
) -> NodeCleanupReport:
    """尽力清理已授权的下载数据。保留原因随卸载回执返回，不能因此中断程序卸载。"""
    from llmpod.apps.node.ops.model_cleanup import remove_downloaded_models
    from llmpod.apps.node.ops.udocker_cleanup import remove_installed_tools

    home = install.home
    report = NodeCleanupReport()
    if cleanup.model_dirs is not None:
        try:
            store = Path(settings.model_store_dir).expanduser()
            await asyncio.to_thread(_check_cache, home, home / "models", store, deployer.repo)
            report.models_removed, report.models_retained = await asyncio.to_thread(
                remove_downloaded_models,
                home,
                cleanup.node_id,
                cleanup.model_dirs,
                cleanup.protected_dirs,
                warnings=report.warnings,
            )
            if cleanup.purge:
                await asyncio.to_thread(_remove_empty, store)
        except Exception:
            log.exception("注销时未能安全清理模型副本")
            report.warnings.append("未能安全清理模型，请检查目录挂载和实例占用")
    if cleanup.images:
        try:
            await asyncio.to_thread(_check_cache, home, home / "udocker", deployer.repo, deployer.repo)
            report.images_removed, report.images_retained = await deployer.remove_downloaded_images(
                cleanup.node_id, warnings=report.warnings
            )
            if cleanup.purge:
                await asyncio.to_thread(remove_installed_tools, home, deployer.repo)
        except Exception:
            log.exception("注销时未能安全清理镜像")
            report.warnings.append("未能完整清理镜像仓库，请检查仓库挂载、工具文件和实例占用")
    return report


def uninstall_programs(install: Installation) -> None:
    """保留目录配置和调优项，去除注册凭据。root 专用入口不属于普通用户。"""
    check_installation(install)
    home = install.home
    names = ["src", "runtime"]
    if not (home / "bin/.dedicated").is_file():
        names.append("bin")
    config = home / ".env"
    kept = [
        line
        for line in config.read_text().splitlines(keepends=True)
        if not re.match(r"^\s*(?:export\s+)?LLMPOD_NODE_(?:TOKEN|BOOTSTRAP_TOKEN|ID)\s*=", line)
    ]
    with tempfile.NamedTemporaryFile("w", dir=home, delete=False) as tmp:
        tmp.writelines(kept)
    Path(tmp.name).replace(config)
    (install.data / "node_token").unlink(missing_ok=True)
    remove_programs(home, names)


def _remove_empty(path: Path) -> None:
    try:
        path.rmdir()
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY):
            raise


def _remove_file(path: Path) -> None:
    """只清理本账号在已核验目录中的普通文件。"""
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError("路径包含软链接")
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            info = os.lstat(path.name, dir_fd=fd)
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise ValueError(f"无法确认文件归属 {path}")
        os.unlink(path.name, dir_fd=fd)
    finally:
        os.close(fd)


def _remove_state(install: Installation) -> None:
    data = install.data
    if data.resolve(strict=True) != data or _has_mount(data):
        raise ValueError("状态目录有挂载或软链接")
    # forget_node 只清空本节点的任务。数据库仍有其他记录时不能随安装一起删除。
    if install.db.exists() and not install.db.is_symlink():
        with closing(sqlite3.connect(install.db.as_uri() + "?mode=ro", uri=True)) as db:
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if tables != [("local_tasks",)] or db.execute("SELECT 1 FROM local_tasks LIMIT 1").fetchone():
                raise ValueError("任务库仍有其他数据")
        _remove_file(install.db)
    for name in ("upgrade-rollbacks.json", "proot.json", "guardian.json"):
        _remove_file(data / name)
    _remove_empty(data / "home")


# 后台守护进程可能来自升级前的运行包。它在 worker 退出后仍会写 guardian.json，
# 随后关闭控制套接字、释放锁。只在拿到原锁且原注销标记仍在时收尾，不能碰同路径的新安装。
_FINISH_GUARD = r"""
set -eu
flock -w 30 "$1"
[[ . -ef "$2/data" && launcher.lock -ef /proc/self/fd/$1 && ! -L launcher.lock ]]
[[ decommissioned -ef /proc/self/fd/$3 && ! -L decommissioned ]]
[[ ! -e node_id && ! -e ../.env && ! -e ../src && ! -e node.sock ]]
if [[ -f guardian.json && ! -L guardian.json && -O guardian.json ]]; then unlink guardian.json; fi
if [[ $4 == remove ]]; then
    unlink decommissioned
    unlink launcher.lock
    cd ..
    rmdir data
    if [[ . -ef "$2" ]]; then rmdir -- "$2" 2>/dev/null || true; fi
fi
"""


def _finish_state(install: Installation, *, remove: bool) -> None:
    completed = install.data / "decommissioned"
    if os.environ.get("LLMPOD_GUARDED"):
        with install.lock.open("rb") as lock, completed.open("rb") as marker:
            subprocess.Popen(
                [
                    "/bin/bash",
                    "-c",
                    _FINISH_GUARD,
                    "llmpod-uninstall",
                    str(lock.fileno()),
                    str(install.home),
                    str(marker.fileno()),
                    "remove" if remove else "keep",
                ],
                cwd=install.data,
                env={"PATH": "/usr/bin:/bin"},
                pass_fds=(lock.fileno(), marker.fileno()),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    elif remove:
        # 前台进程可能是容器 PID 1，此时必须在退出前自行收尾。
        control = install.data / "node.sock"
        if control.is_socket():
            control.unlink()
        _remove_file(completed)
        _remove_file(install.lock)
        _remove_empty(install.data)
        if not install.home.is_mount():
            _remove_empty(install.home)


def purge_installation(install: Installation, report: NodeCleanupReport) -> None:
    """程序已卸载。只清理已知的运行文件，不能递归删除安装根目录。"""
    home = install.home
    logs = home / "logs"
    try:
        if logs.exists() and not _has_mount(logs):
            for root in (settings.model_store_dir, settings.udocker_repo_dir):
                if logs.is_relative_to(Path(root).expanduser().resolve()):
                    raise ValueError("日志目录与模型或镜像仓库重叠")
            _remove_file(logs / "node.log")
            _remove_empty(logs)
        _remove_empty(home / "tmp")
    except (OSError, ValueError):
        log.exception("注销时保留日志或临时目录")
        report.warnings.append("未能清理日志或临时目录")
    try:
        _remove_file(home / ".env")
        _remove_state(install)
        # 有宿主保留内容时留下注销标记与锁，允许用新命令在原路径重新安装。
        remaining = set(os.listdir(home)) - {"data"}
        state = set(os.listdir(install.data)) - {"launcher.lock", "decommissioned"}
        control = install.data / "node.sock"
        if not control.is_symlink() and control.is_socket():
            state.discard("node.sock")
        if remaining - {"bin"} or state:
            report.warnings.append("安装目录中仍有未确认归属或受保护的数据，已保留")
        _finish_state(install, remove=not remaining and not state)
    except (OSError, ValueError, sqlite3.Error):
        log.exception("注销时保留未能安全清理的状态文件")
        report.warnings.append("未能清理全部配置和状态文件，请核对安装目录")
