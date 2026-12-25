"""用真实 PTY 驱动自动选择和 udocker 菜单，安装写入前截取结果。"""

import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import unicodedata

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
pytestmark = pytest.mark.skipif(not shutil.which("script"), reason="需要 script 模拟终端")


def _terminal(tmp_path, keys, *, ascend=False, columns=64):
    def executable(name, content):
        path = tmp_path / name
        path.write_text("#!/bin/bash\n" + content)
        path.chmod(0o755)

    executable("docker", "exit 1")
    executable("nvidia-smi", "exit 1")
    executable("lspci", "exit 1")
    executable("ip", "echo '2: eth0 inet 192.0.2.9/24 scope global eth0'")
    executable("nproc", "echo 8")
    executable(
        "npu-smi",
        """cat <<'INFO'
| npu-smi 25.5.5                   Version: 25.5.5 |
| 4     Ascend910           | OK            | 174.3       51                0    / 0             |
| 0     8                   | 0000:0A:00.0  | 0           0    / 0          3149 / 65536         |
| 4     Ascend910           | OK            | -           53                0    / 0             |
| 1     9                   | 0000:0B:00.0  | 0           0    / 0          2875 / 65536         |
INFO
""".replace("Ascend910", ascend if isinstance(ascend, str) else "Ascend910")
        if ascend
        else "exit 1",
    )
    native = (SCRIPTS / "udocker/addnode.sh").read_text().split("# New intermediate directories")[0]
    native += 'echo "RESULT $NODE_NAME $NETWORK_MODE $NODE_IP $CPU_ONLY $root $store $model"\n'
    source = (SCRIPTS / "addnode_auto.sh").read_text()
    for name, value in {
        "native_script": native,
        "docker_script": "exit 5",
        "ignored": "",
        "addnode_ui": (SCRIPTS / "addnode_ui.sh").read_text(),
        "network_mode": "tunnel",
        "alternate_token": "switch-allowed",
        "cluster_id": "1",
        "node_ip": "",
    }.items():
        source = source.replace("{{" + name + "}}", value)
    installer = tmp_path / "install.sh"
    installer.write_text(source)
    command = (
        f"stty rows 24 cols {columns}; before=$(stty -g); bash -s < {shlex.quote(str(installer))}; "
        'rc=$?; test "$before" = "$(stty -g)" || exit 90; exit "$rc"'
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("LLMPOD_")}
    env.update(
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        LLMPOD_HOME=str(tmp_path / "node"),
        LLMPOD_NODE_NAME="gpu-node",
        ASCEND_VISIBLE_DEVICES="9,8",
    )
    result = subprocess.run(
        ["script", "-q", "-e", "-c", command, "/dev/null"],
        input=keys,
        env=env,
        capture_output=True,
        text=True,
        timeout=12,
    )
    assert result.returncode != 90, "终端未恢复"
    assert "\x1b[?1049h" not in result.stdout
    output = re.sub(r"\x1b\[[?0-9;]*[a-zA-Z]", "", result.stdout)
    for row in output.splitlines():
        if row.startswith(("│", "╭", "╰")):
            assert sum(2 if unicodedata.east_asian_width(c) in "FW" else 1 for c in row) == min(columns - 1, 64), row
    return result.returncode, output


def test_native_ascend_and_inline_edit(tmp_path):
    rc, output = _terminal(tmp_path, "\nu\x1b[H\x0bnode-9\n\x1b[Bu\x1b[D\n\n1", ascend=True)
    assert rc == 0, output
    assert "2 × Ascend910 64.0 GiB · 驱动 25.5.5" in output
    assert "是否以 CPU" not in output
    assert "RESULT node-9 direct 192.0.2.9 0" in output
    assert "4/4  安装节点" in output


def test_native_cpu_explicit_consent_and_tunnel_ip(tmp_path):
    rc, output = _terminal(tmp_path, "\n\x1b[B\n\n1", columns=40)
    assert rc == 0, output
    assert "是否以 CPU 模式接入" in output and "多机 PP" in output
    assert "RESULT gpu-node tunnel 192.0.2.9 1" in output


@pytest.mark.parametrize("keys", ["q", "\n\n", "\n\x1b[Dq"])
def test_cancel_and_default_cpu_refusal_restore_terminal(tmp_path, keys):
    rc, output = _terminal(tmp_path, keys)
    assert rc == 1, output
    assert "RESULT" not in output


def test_native_310p_is_not_cpu_only(tmp_path):
    rc, output = _terminal(tmp_path, "\n\n1", ascend="310P3")
    assert rc == 0, output
    assert "2 × 310P3" in output
    assert "RESULT gpu-node tunnel 192.0.2.9 0" in output
