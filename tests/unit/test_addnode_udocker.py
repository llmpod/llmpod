"""Exercise the udocker installer's terminal output without a network or Node."""

import os
from pathlib import Path
import subprocess


def _download_functions():
    template = (Path(__file__).resolve().parents[2] / "scripts/udocker/addnode.sh").read_text()
    return template[template.index("download_progress() {") : template.index("unpack() {")]


def test_download_limits_connection_time_only():
    script = (
        _download_functions()
        + r"""
base=https://example.org/node
curl() { echo "$@"; }
fetch source.tar.gz.sha256
fetch source.tar.gz
fetch runtime.tar.gz
"""
    )
    args = subprocess.check_output(["bash", "-euo", "pipefail", "-c", script], text=True).splitlines()
    assert len(args) == 3
    for line in args:
        assert "--max-time" not in line and "-m" not in line.split()
        assert "--connect-timeout 15" in line and "--retry 2" in line


def test_download_progress_keeps_curl_errors_and_handles_unknown_size():
    script = (
        _download_functions()
        + r"""
base=https://example.org/node
curl() {
    printf '  %% Total    %% Received\n    Dload  Upload  Speed\n' >&2
    printf '\r 75  100M  75  75M  0  0  3M  0  0:00:33  0:00:25  0:00:08  3M' >&2
    printf '\r100   80M   0  80M  0  0  4M  0  --:--:--  0:00:26  --:--:--  4M' >&2
    printf '\rcurl: (18) transfer closed\n' >&2
    return 18
}
fetch runtime.tar.gz
"""
    )
    master, slave = os.openpty()
    try:
        result = subprocess.run(["bash", "-euo", "pipefail", "-c", script], stdout=slave, stderr=slave, timeout=5)
        assert result.returncode == 18
        os.set_blocking(master, False)
        output = os.read(master, 4096).decode()
    finally:
        os.close(master)
        os.close(slave)
    assert "75%  75MB / 100MB  3MB/s" in output
    assert "已下载 80MB  4MB/s" in output and "100%" not in output
    assert "curl: (18) transfer closed" in output
    assert "下载失败（curl 18）https://example.org/node/runtime.tar.gz" in output
