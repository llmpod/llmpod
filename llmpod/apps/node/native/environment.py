"""udocker 镜像拉取与节点升级共用的下载环境。"""

import os
from pathlib import Path
import re


def download_env() -> dict[str, str]:
    # 昇腾平台预加载的 glibc libgomp 与内置 musl curl 不兼容。只改下载进程的环境。
    env = os.environ.copy()
    preload = env.get("LD_PRELOAD")
    if not preload:
        return env
    libs = re.split(r"[ :]+", preload)
    keep = [lib for lib in libs if lib and not re.fullmatch(r"libgomp\.so(?:\.\d+)*", Path(lib).name)]
    if not keep:
        del env["LD_PRELOAD"]
    elif len(keep) != len(libs):
        env["LD_PRELOAD"] = ":".join(keep)
    return env
