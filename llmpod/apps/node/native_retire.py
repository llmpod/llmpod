"""Web 注销时由持有 launcher.lock 的普通用户进程卸载本节点程序。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile

from llmpod.apps.node.native_cli import remove_programs
from llmpod.apps.node.native_launcher import Installation
from llmpod.apps.node.native_state import required_runtime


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
