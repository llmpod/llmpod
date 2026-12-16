"""addnode 引导脚本的 NVIDIA 驱动检测分支：驱动残留应询问用户是否忽略残留。

场景来自线上：CPU 机器（无 NVIDIA 显示设备）残留了 GPU 机器搬来的 nvidia-smi。
脚本原先把「nvidia-smi -L 失败」直接当命令缺失崩溃，修复后一律先经过确认口：
残留场景提示「输入 y 忽略 NVIDIA 驱动残留继续」，用户确认后才跳过 NVIDIA。本测试桩掉
lspci/nvidia-smi，只截取检测片段执行，校验分支走向。
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.unit.test_addnode_driver_install import _stub

TEMPLATE = Path(__file__).resolve().parents[2] / "scripts" / "addnode_template.sh"


# 截取「硬件探测 + 驱动检测分支」两段，不包含 prompt_install_driver / handle_* 的定义，
# 以免覆盖下方注入的桩。
_HW_START = "# 只识别显示设备"
_HW_END = "# 检测到 NVIDIA GPU 但没有驱动"
_BRANCH_START = "# 驱动不可用时，确认是否跳过 NVIDIA。"
_BRANCH_END = "# 前置依赖就绪，进入参数确认与安装展示。"


def _detection_snippet() -> str:
    source = TEMPLATE.read_text()
    hardware = source[source.index(_HW_START) : source.index(_HW_END)]
    branch = source[source.index(_BRANCH_START) : source.index(_BRANCH_END)]
    return hardware + "\n" + branch


def _run(
    tmp_path: Path,
    *,
    lspci_present: bool,
    lspci_nvidia: bool,
    driver_ok: bool,
    confirm_answer: str = "y",
    pci_exit: int = 0,
    skip: bool = False,
):
    """跑检测片段，返回 (completed, 确认口收到的参数行)。

    confirm_answer 模拟用户在确认口输入；y = 同意继续，其他 = 退出。
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.touch()

    if lspci_present:
        vendor_line = (
            "01:00.0 VGA compatible controller: NVIDIA Corporation GA102 [GeForce RTX 3090]"
            if lspci_nvidia
            else "00:02.0 VGA compatible controller: Intel Corporation UHD Graphics"
        )
        _stub(bin_dir / "lspci", f"echo '{vendor_line}'\nexit {pci_exit}\n")
        (bin_dir / "grep").symlink_to(shutil.which("grep"))

    _stub(bin_dir / "nvidia-smi", "exit " + ("0\n" if driver_ok else "1\n"))

    # 确认口桩：记录调用与提示文案；非 y 的回答按真实脚本语义退出。
    stubs = (
        'bootstrap_confirm_or_exit() { printf "%s\\n" "$*" >> "$CALLS"; '
        f'[ "{confirm_answer}" = "y" ] || exit 1; }}\n'
        'handle_missing_nvidia_driver() { echo handle >> "$CALLS"; GPU_SKIP_REASON="需安装驱动"; }\n'
    )
    script = tmp_path / "run.sh"
    script.write_text(
        "#!/bin/bash\n"
        "set -e\n"
        f'CALLS="{calls}"\n'
        f"{stubs}{_detection_snippet()}"
        'echo "__REASON=$GPU_SKIP_REASON"\n'
        'echo "__DRIVER_OK=$NVIDIA_DRIVER_OK"\n'
    )
    script.chmod(0o755)
    # PATH 只含测试目录：宿主若装了真 lspci 会干扰「未安装 lspci」这一支。
    # bash 用绝对路径调用，否则子进程按这个精简 PATH 找不到解释器。
    path = str(bin_dir)
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, str(script)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": path, "CALLS": str(calls), "LLMPOD_SKIP_NVIDIA_DRIVER_INSTALL": "yes" if skip else "no"},
    )
    return result, [line for line in calls.read_text().splitlines() if line]


def test_leftover_driver_asks_before_skipping_nvidia(tmp_path):
    """探测过、没有 NVIDIA 显示设备 → 先询问，用户输入 y 才忽略 NVIDIA 驱动残留继续。"""
    result, confirms = _run(tmp_path, lspci_present=True, lspci_nvidia=False, driver_ok=False)
    assert result.returncode == 0, result.stderr
    assert len(confirms) == 1
    assert "未检测到 NVIDIA 显示设备" in confirms[0]
    assert "忽略 NVIDIA 驱动残留继续安装" in confirms[0]
    assert "__REASON=无 NVIDIA 显示设备，忽略驱动残留" in result.stdout
    assert "__DRIVER_OK=0" in result.stdout


@pytest.mark.parametrize("answer", ["", "n"])
def test_leftover_driver_declined_exits(tmp_path, answer):
    """残留场景用户不输入 y（回车或 n）→ 脚本中止，不继续安装。"""
    result, confirms = _run(tmp_path, lspci_present=True, lspci_nvidia=False, driver_ok=False, confirm_answer=answer)
    assert result.returncode != 0
    assert "__REASON" not in result.stdout


@pytest.mark.parametrize(
    ("lspci_present", "lspci_nvidia"),
    [
        (True, True),  # 有硬件、驱动坏
        (False, False),  # 没 lspci，无法断言无卡
    ],
)
def test_unverifiable_or_broken_driver_still_asks(tmp_path, lspci_present, lspci_nvidia):
    result, confirms = _run(tmp_path, lspci_present=lspci_present, lspci_nvidia=lspci_nvidia, driver_ok=False)
    assert result.returncode == 0, result.stderr
    assert len(confirms) == 1
    assert "NVIDIA 驱动不可用" in confirms[0]
    assert "__REASON=NVIDIA 驱动不可用" in result.stdout


def test_healthy_driver_marks_ready(tmp_path):
    result, confirms = _run(tmp_path, lspci_present=True, lspci_nvidia=True, driver_ok=True)
    assert result.returncode == 0, result.stderr
    assert confirms == []
    assert "NVIDIA 驱动已就绪。" in result.stdout
    assert "__DRIVER_OK=1" in result.stdout


def test_failed_pci_scan_cannot_confirm_residue(tmp_path):
    result, confirms = _run(tmp_path, lspci_present=True, lspci_nvidia=False, driver_ok=False, pci_exit=1)
    assert result.returncode == 0
    assert "NVIDIA 驱动不可用" in confirms[0]
    assert "驱动残留" not in confirms[0]


def test_explicit_skip_ignores_confirmed_residue(tmp_path):
    result, confirms = _run(tmp_path, lspci_present=True, lspci_nvidia=False, driver_ok=False, skip=True)
    assert result.returncode == 0
    assert confirms == []
    assert "__REASON=无 NVIDIA 显示设备，忽略驱动残留" in result.stdout


@pytest.mark.parametrize(("answer", "accepted"), [("y", True), ("", False), ("n", False)])
def test_confirmation_requires_explicit_yes_on_terminal(tmp_path, answer, accepted):
    source = TEMPLATE.read_text()
    confirm = source[source.index("bootstrap_confirm_or_exit()") : source.index("detect_cpu_arch()")]
    path = tmp_path / "confirm.sh"
    path.write_text(f'{confirm}\nbootstrap_confirm_or_exit "设备不可用"\necho continued\n')
    result = subprocess.run(
        ["script", "-q", "-e", "-c", f"/bin/bash {shlex.quote(str(path))}", "/dev/null"],
        input=answer + "\n",
        env={"PATH": "/bin:/usr/bin"},
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert (result.returncode == 0) == accepted
    assert ("continued" in result.stdout) == accepted
