"""只回收当前节点下载且仍与本机记录一致的模型文件。"""

from collections import Counter
from contextlib import contextmanager, suppress
import json
import logging
import os
from pathlib import Path
import stat
import tempfile

from llmpod.apps.node.ops.model_dir import model_host_path
from llmpod.config.enums import ModelSource
from llmpod.config.settings import settings
from llmpod.tunnel.schemas import MANIFEST_FILE_NAME, EnsureModelPayload

log = logging.getLogger(__name__)


def _paths(home: Path, model_id: int, local_dir: str) -> tuple[Path, Path]:
    if type(model_id) is not int or model_id <= 0 or not home.is_absolute() or home == home.parent:
        raise ValueError("模型或安装目录无效")
    root = Path(settings.model_store_dir).expanduser()
    deployer = settings.deployer_type.strip().lower()
    if deployer == "docker":
        # Docker 安装脚本把宿主模型目录挂入集群路径。清理前由节点复核挂载和独占性。
        if (
            not root.is_absolute()
            or root == root.parent
            or Path(settings.node_id_file).absolute() != home / "data/node_id"
        ):
            raise ValueError("Docker 节点目录无效")
        relative = Path(local_dir).relative_to(root)
    elif deployer == "udocker" and root == home / "models" and not root.is_mount():
        relative = Path(local_dir).relative_to(settings.udocker_model_root)
    else:
        raise ValueError("不是本节点专用的模型目录")
    directory = Path(model_host_path(local_dir, settings))
    if not relative.parts or ".." in relative.parts or directory != root / relative:
        raise ValueError("模型目录映射不一致")
    record = home / "data" / f"downloaded-model-{model_id}.json"
    if directory.resolve() != directory or record.resolve() != record:
        raise ValueError("模型或下载记录路径含符号链接")
    if directory.is_mount():
        raise ValueError("模型目录是挂载点")
    return directory, record


def _signature(info: os.stat_result) -> list[int]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise ValueError("文件非当前用户独占的普通文件")
    return [info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns]


def _snapshot(directory: Path, node_id: str, model_id: int, local_dir: str) -> dict:
    manifest = directory / MANIFEST_FILE_NAME
    files = {manifest.name: _signature(manifest.lstat())}
    data = json.loads(manifest.read_bytes())
    names = data.get("files") if isinstance(data, dict) else None
    if not node_id or not isinstance(names, list) or not names:
        raise ValueError("缺少节点身份或模型清单")
    for name in names:
        if not isinstance(name, str) or name in files:
            raise ValueError("模型清单文件名无效")
        relative = Path(name)
        if not relative.parts or relative.is_absolute() or ".." in relative.parts or str(relative) != name:
            raise ValueError("模型清单路径无效")
        path = directory / relative
        if path.resolve(strict=True) != path:
            raise ValueError("模型文件路径含符号链接")
        files[name] = _signature(path.lstat())
    device = directory.stat().st_dev
    if any(signature[0] != device for signature in files.values()):
        raise ValueError("模型目录下存在其他文件系统")
    snapshot = {"node_id": node_id, "model_id": model_id, "local_dir": local_dir, "files": files}
    if settings.deployer_type.strip().lower() == "docker":
        snapshot["docker_model_root"] = settings.model_host_store_dir or settings.model_store_dir
    return snapshot


def record_downloaded_model(node_id: str, payload: EnsureModelPayload, directory: Path) -> None:
    """下载清单会随模型复制，归属记录单独存到本机 data 目录。记录失败时保留模型。"""
    if ModelSource.is_node_source(payload.source):
        return
    try:
        if settings.deployer_type.strip().lower() == "docker":
            identity = Path(settings.node_id_file).absolute()
            if not os.environ.get("LLMPOD_NODE_CONTAINER_NAME") or identity.read_text().strip() != node_id:
                return
            home = identity.parent.parent
        else:
            home = Path(os.environ["LLMPOD_HOME"])
        target, record = _paths(home, payload.model_id, payload.local_dir)
        if target != directory:
            return
        snapshot = _snapshot(target, node_id, payload.model_id, payload.local_dir)
        with tempfile.NamedTemporaryFile("w", dir=record.parent, delete_on_close=False) as tmp:
            json.dump(snapshot, tmp)
            tmp.close()
            Path(tmp.name).replace(record)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        log.warning("未能记录模型 %s 的下载文件，注销时将保留该模型：%s", payload.model_id, exc)


@contextmanager
def _open_parent(path: Path):
    # 删除前逐层打开目录，防止核对后父目录被替换成指向其他模型的软链接。
    fd = os.open("/", os.O_DIRECTORY)
    try:
        for part in path.parent.parts[1:]:
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _remove_files(directory: Path, files: dict[str, list[int]]) -> None:
    parents = {directory}
    # 清单最后移除。未列入清单的用户文件和缓存目录始终保留。
    for name in reversed(files):
        path = directory / name
        with _open_parent(path) as fd:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if _signature(info) != files[name]:
                raise ValueError("删除前文件已变化")
            os.unlink(path.name, dir_fd=fd)
        for parent in path.parents:
            if parent == directory:
                break
            parents.add(parent)
    for parent in sorted(parents, reverse=True):
        with suppress(OSError), _open_parent(parent) as fd:
            os.rmdir(parent.name, dir_fd=fd)


def _shared_directories(models: dict[int, str], protected: list[str]) -> set[Path]:
    """集群目录和就地导入的宿主机目录可能指向同一份数据。父子目录也不能分别删除。"""
    paths = Counter()
    for local_dir in [*models.values(), *protected]:
        path = Path(model_host_path(local_dir, settings).strip())
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("模型目录无法安全映射")
        paths[path.resolve()] += 1
    shared = {path for path, count in paths.items() if count > 1}
    for path in paths:
        for parent in path.parents:
            if parent in paths:
                shared.update((path, parent))
    return shared


def remove_downloaded_models(
    home: Path,
    node_id: str,
    models: dict[int, str],
    protected: list[str] | None = None,
    *,
    warnings: list[str] | None = None,
) -> tuple[int, int]:
    """按管理端白名单逐个核对私有下载记录，返回已删除数和保留数。"""
    try:
        shared = _shared_directories(models, protected or [])
    except (OSError, ValueError, RuntimeError) as exc:
        log.warning("无法排除共享目录，保留全部模型：%s", exc)
        return 0, len(models)
    removed = kept = 0
    for model_id, local_dir in models.items():
        try:
            directory, record = _paths(home, model_id, local_dir)
            if directory in shared:
                raise ValueError("目录与其他模型重叠")
            if not directory.exists():
                continue
            info = record.lstat()
            _signature(info)
            if info.st_mode & 0o077:
                raise ValueError("下载记录非节点私有文件")
            saved = json.loads(record.read_bytes())
            snapshot = _snapshot(directory, node_id, model_id, local_dir)
            if saved != snapshot:
                raise ValueError("模型归属或文件已变化")
            parents = {(directory / name).parent for name in snapshot["files"]}
            if not all(os.access(parent, os.W_OK | os.X_OK) for parent in parents):
                raise PermissionError("模型目录缺少写入或执行权限")
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            kept += 1
            log.warning("注销时保留模型 %s：%s", model_id, exc)
            continue
        try:
            _remove_files(directory, snapshot["files"])
            record.unlink()
            removed += 1
        except (OSError, ValueError) as exc:
            log.warning("注销时模型 %s 清理中断：%s", model_id, exc)
            if warnings is not None:
                warnings.append(f"模型 {model_id} 可能只删除了部分文件，请核对节点日志")
    return removed, kept
