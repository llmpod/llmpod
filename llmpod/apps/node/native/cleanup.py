"""注销时核对并回收随运行环境安装的 udocker 工具，保留镜像、实例和用户文件。"""

from contextlib import ExitStack
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import tarfile

_TOOLS = {"bin", "lib", "doc"}
_DIRS = _TOOLS | {
    "containers",
    "layers",
    "repos",
    "base",
    ".llmpod",
    ".llmpod/workloads",
    ".llmpod/image-locks",
    ".llmpod/tmp",
}
_WORKLOAD = r"\.llmpod/workloads/[a-zA-Z0-9][a-zA-Z0-9_-]{0,199}"
_LOCK = re.compile(
    r"\.llmpod/pull\.lock|\.llmpod/image-locks/[a-f0-9]{32}\.lock|layers/\.llmpod-download\.lock"
    r"|base/\.[a-f0-9]{64}\.lock|" + _WORKLOAD + "/lock"
)


def _open_dir(stack: ExitStack, parent: int, name: str) -> int:
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    if os.fstat(fd).st_uid != os.geteuid():
        raise ValueError(f"udocker 目录不属于当前用户 {name}")
    return fd


def _scan_repository(root: int, stack: ExitStack) -> tuple[dict[Path, int], dict[Path, os.stat_result], bool]:
    """只进入已知目录。存在保留数据时，不移除仓库结构及锁。"""
    dirs = {Path(): root}
    locks = {}
    empty = True
    pending = [Path()]
    while pending:
        parent = pending.pop()
        fd = dirs[parent]
        for name in os.listdir(fd):
            path = parent / name
            info = os.lstat(name, dir_fd=fd)
            if parent == Path("containers") or (parent == Path(".llmpod/tmp") and name.startswith("create-")):
                raise ValueError("udocker 仍有实例")
            if re.fullmatch(_WORKLOAD, str(parent)) and name in ("run.json", "workload.json"):
                raise ValueError("udocker 仍有实例记录")
            if _LOCK.fullmatch(str(path)):
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_size:
                    raise ValueError(f"udocker 锁文件异常 {path}")
                lock = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                stack.callback(os.close, lock)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not os.path.samestat(info, os.fstat(lock)):
                    raise ValueError(f"udocker 锁文件已变化 {path}")
                locks[path] = info
                continue
            # 镜像可以有多层命名空间，不能跟随标签下指向 layers 的链接。
            namespace = path.parts[0] == "repos" and stat.S_ISDIR(info.st_mode)
            namespace = namespace and re.fullmatch(r"[a-z0-9]+(?:[._-]+[a-z0-9]+)*", name) is not None
            if str(path) in _DIRS or namespace or re.fullmatch(_WORKLOAD, str(path)):
                dirs[path] = _open_dir(stack, fd, name)
                if str(path) not in _TOOLS:
                    pending.append(path)
            else:
                empty = False
    return dirs, locks, empty


def _verify_file(tar: tarfile.TarFile, item: tarfile.TarInfo, fd: int, path: Path) -> os.stat_result:
    info = os.lstat(path.name, dir_fd=fd)
    if info.st_uid != os.geteuid() or info.st_nlink != 1:
        raise ValueError(f"udocker 工具归属不明 {path}")
    if item.issym() and stat.S_ISLNK(info.st_mode):
        if item.linkname != os.readlink(path.name, dir_fd=fd):
            raise ValueError(f"udocker 工具链接已改变 {path}")
    elif item.isfile() and stat.S_ISREG(info.st_mode) and info.st_size == item.size:
        expected = tar.extractfile(item)
        if expected is None:
            raise ValueError(f"无法读取 udocker 工具 {path}")
        file_fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with expected, os.fdopen(file_fd, "rb") as actual:
            while block := expected.read(256 * 1024):
                if actual.read(len(block)) != block:
                    raise ValueError(f"udocker 工具内容已改变 {path}")
    else:
        raise ValueError(f"udocker 工具不匹配 {path}")
    return info


def _verify_tools(home: Path, dirs: dict[Path, int]) -> dict[Path, os.stat_result]:
    """与安装时的工具包逐项核对。只读取 tar，不从中解包或跟随链接。"""
    checksums = home / "runtime/NOTICES/SHA256SUMS"
    if checksums.resolve(strict=True) != checksums or not checksums.is_file():
        raise ValueError("工具包清单路径异常")
    rows = re.findall(r"^([a-f0-9]{64})  (udocker-englib-[0-9.]+\.tar\.gz)$", checksums.read_text(), re.MULTILINE)
    if len(rows) != 1:
        raise ValueError("无法确定随包的 udocker 工具版本")
    digest, name = rows[0]
    archive = home / "runtime/tools" / name
    if archive.resolve(strict=True) != archive or not archive.is_file():
        raise ValueError("工具包路径异常")
    tools = {}
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("udocker 工具包校验失败")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|gz") as tar:
            for item in tar:
                if item.isdir() or not item.name.startswith("udocker_dir/"):
                    continue
                path = Path(item.name).relative_to("udocker_dir")
                if len(path.parts) != 2 or path.parts[0] not in _TOOLS or path.name == ".." or path in tools:
                    raise ValueError("udocker 工具包文件名异常")
                tools[path] = _verify_file(tar, item, dirs[path.parent], path)
    if {path.parts[0] for path in tools} != _TOOLS or Path("lib/VERSION") not in tools:
        raise ValueError("udocker 工具包不完整")
    return tools


def remove_installed_tools(home: Path, repo: Path) -> None:
    """由持锁的注销流程在检查完挂载及进程、完成镜像清理后调用。"""
    if home == home.parent or home.resolve() != home or repo != home / "udocker":
        raise ValueError("非本节点默认的 udocker 仓库")
    if not os.path.lexists(repo):
        return
    try:
        with ExitStack() as stack:
            parent = os.open(home, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, parent)
            root = _open_dir(stack, parent, "udocker")
            dirs, locks, empty = _scan_repository(root, stack)
            files = {}
            if any(os.listdir(dirs[Path(name)]) for name in _TOOLS if Path(name) in dirs):
                tools = _verify_tools(home, dirs)
                # 启动器据此判断工具已就绪。中途退出后，重新安装必须能恢复整套工具。
                version = Path("lib/VERSION")
                files[version] = tools.pop(version)
                files.update(tools)
            if empty:
                files.update(locks)
            for path, info in files.items():
                fd = dirs[path.parent]
                current = os.lstat(path.name, dir_fd=fd)
                if not os.path.samestat(current, info) or current.st_ctime_ns != info.st_ctime_ns:
                    raise ValueError(f"删除前文件已变化 {path}")
                os.unlink(path.name, dir_fd=fd)
            for path in reversed(dirs):
                if not empty and str(path) not in _TOOLS:
                    continue
                fd = dirs[path.parent] if path.name else parent
                name = path.name or "udocker"
                if not os.path.samestat(os.fstat(dirs[path]), os.lstat(name, dir_fd=fd)):
                    raise ValueError(f"删除前目录已变化 {path}")
                try:
                    os.rmdir(name, dir_fd=fd)
                except OSError as exc:
                    if exc.errno != errno.ENOTEMPTY:
                        raise
    except (OSError, tarfile.TarError, KeyError, EOFError) as exc:
        raise ValueError("无法确认 udocker 工具完整性或仓库空闲状态") from exc
