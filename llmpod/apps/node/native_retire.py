"""Web 注销时由持有 launcher.lock 的普通用户进程卸载本节点程序。"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import re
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


def _check_cache(home: Path, root: Path, configured: Path, repo: Path) -> None:
    """外部目录、独立挂载、存在其他实例或未完成创建的仓库一律保留。"""
    from llmpod.apps.node.native_upgrade import check_idle

    if configured != root or root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("数据目录并非本安装的专用目录")
    if root.stat().st_uid != os.geteuid():
        raise ValueError("数据目录不属于当前用户")
    # is_mount 无法识别同设备上的 bind 挂载。
    for line in _MOUNTINFO.read_text(errors="surrogateescape").splitlines():
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
        if Path(mount).is_relative_to(root):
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
        except Exception:
            log.exception("注销时未能安全清理模型副本")
            report.warnings.append("未能安全清理模型，请检查目录挂载、实例占用及节点日志")
    if cleanup.images:
        try:
            await asyncio.to_thread(_check_cache, home, home / "udocker", deployer.repo, deployer.repo)
            report.images_removed, report.images_retained = await deployer.remove_downloaded_images(
                cleanup.node_id, warnings=report.warnings
            )
        except Exception:
            log.exception("注销时未能安全清理镜像")
            report.warnings.append("未能安全清理镜像，请检查仓库挂载、实例占用及节点日志")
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
