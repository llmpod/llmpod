"""Web 注销时由持有 launcher.lock 的普通用户进程卸载本节点程序。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile

from llmpod.apps.node.native_cli import _remove_programs
from llmpod.apps.node.native_launcher import Installation
from llmpod.apps.node.native_state import required_runtime


def check_installation(install: Installation) -> None:
    home = install.home
    if (
        os.geteuid() == 0
        or home.resolve() != home
        or home == Path("/")
        or not (home / "src/llmpod/apps/node/app.py").is_file()
        or not (home / "runtime/python/bin/python3").is_file()
        or (home / "data").is_symlink()
        or (home / "tmp").is_symlink()
        or os.path.lexists(home / "tmp/install")
        or (home / "bin").is_symlink()
        or any((home / name).stat().st_uid != os.geteuid() for name in ("src", "runtime", "data", "tmp", ".env"))
        or not os.access(home, os.W_OK | os.X_OK)
        or (home / ".env").is_symlink()
        or not (home / ".env").is_file()
        or not re.fullmatch("[0-9a-f]{64}", install.runtime_id)
        or install.runtime_id != required_runtime(install.src)
    ):
        raise RuntimeError("无法确认 udocker 安装目录，取消自动卸载")
    install.check_programs()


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
    _remove_programs(home, names)
