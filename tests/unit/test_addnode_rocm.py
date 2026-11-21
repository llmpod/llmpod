"""节点引导脚本的 AMD 设备段：探测、设备直通、ROCm 目录条件挂载。

只跑模板里抽出的函数体（stub 掉外部命令），不真的安装节点。目录经位置参数注入
（与 ``ensure_nvidia_cdi_specs`` / ``prepare_nvidia_runtime`` 同法），不依赖环境变量。
"""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[2] / "scripts" / "addnode_template.sh"


def _extract(name: str) -> str:
    source = TEMPLATE.read_text()
    match = re.search(rf"^{name}\(\) \{{.*?^\}}$", source, re.M | re.S)
    assert match, f"{name} 不在模板里"
    return match.group(0)


def _run(tmp_path: Path, script: str) -> str:
    path = tmp_path / "probe.sh"
    path.write_text("set -u\n" + script + "\n")
    out = subprocess.run(["bash", str(path)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout


def _drm(tmp_path: Path, cards: dict[str, str]) -> Path:
    """造 sysfs 卡片目录：{card 名: PCI 厂商号}。"""
    root = tmp_path / "drm"
    root.mkdir()
    for card, vendor in cards.items():
        dev = root / card / "device"
        dev.mkdir(parents=True)
        (dev / "vendor").write_text(f"{vendor}\n")
    return root


def _detect(tmp_path: Path, drm_dir: Path) -> str:
    return _run(
        tmp_path,
        _extract("amd_devices_present")
        + f"\nif amd_devices_present {shlex.quote(str(drm_dir))}; then echo yes; else echo no; fi",
    ).strip()


def test_amd_detection_true_when_amd_card_present(tmp_path):
    root = _drm(tmp_path, {"card0": "0x1002", "card1": "0x1af4"})

    assert _detect(tmp_path, root) == "yes"


def test_amd_detection_true_when_vendor_file_lacks_trailing_newline(tmp_path):
    """sysfs 的 vendor 文件末行无换行时 read 返回非零，但值有效——不能据此漏掉真卡。"""
    root = _drm(tmp_path, {"card0": "0x1002"})
    (root / "card0" / "device" / "vendor").write_text("0x1002")

    assert _detect(tmp_path, root) == "yes"


def test_amd_detection_false_without_amd_card(tmp_path):
    root = _drm(tmp_path, {"card0": "0x10de", "card1": "0x1af4"})

    assert _detect(tmp_path, root) == "no"


def test_amd_detection_false_when_sysfs_missing(tmp_path):
    assert _detect(tmp_path, tmp_path / "nope") == "no"


def _run_flags(tmp_path: Path, rocm_dir: Path) -> list[str]:
    out = _run(
        tmp_path,
        _extract("amd_run_flags")
        + f'\nRUN_FLAGS=(); amd_run_flags {shlex.quote(str(rocm_dir))}; printf "%s\\n" "${{RUN_FLAGS[@]}}"',
    )
    return out.split()


def test_rocm_mount_skipped_when_dir_absent(tmp_path):
    """宿主没有 ROCm 目录 → 只给设备直通，不挂载（避免容器里出现空的假目录）。"""
    lines = _run_flags(tmp_path, tmp_path / "no-rocm")

    assert "--device" in lines and "/dev/kfd" in lines and "/dev/dri" in lines
    assert "-v" not in lines


def test_rocm_mount_added_when_dir_present(tmp_path):
    """宿主装了 ROCm → 额外只读挂载该目录。"""
    rocm = tmp_path / "rocm"
    rocm.mkdir()
    lines = _run_flags(tmp_path, rocm)

    assert "-v" in lines
    assert f"{rocm}:{rocm}:ro" in lines
