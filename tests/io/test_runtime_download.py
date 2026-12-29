"""Exercise the same Bash downloader used during installation and native upgrades."""

import hashlib
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "llmpod/apps/node/native/runtime_download.sh"
DIGEST = hashlib.sha256(b"verified").hexdigest()
NAME = f"llmpod-runtime-{DIGEST}-linux-arm64.tar.gz"


def download(tmp_path, scenario):
    script = r"""
source "$1"
scenario=$2
curl() {
    local target="" provider="" args="$*"
    while (( $# )); do
        case "$1" in
            --output) shift; target=$1 ;;
            https://github.com/llmpod/llmpod/releases/download/node-runtime/*) provider=github ;;
            https://cnb.cool/btpanel/llmpod/-/releases/download/node-runtime/*) provider=cnb ;;
            https://llmpod.ai/src/download/node/*) provider=origin ;;
        esac
        shift
    done
    echo "$args" >> calls
    if [[ $args == *--range* ]]; then
        case "$scenario:$provider" in
            offline:*) echo "000 0"; return 28 ;;
            missing:github) echo "404 999999"; return 22 ;;
            *:github) echo "206 3000.0" ;;
            *:cnb) echo "206 2000" ;;
            *:origin) echo "200 1000"; return 23 ;;
        esac
        return 0
    fi
    echo "$provider" >> order
    case "$scenario:$provider" in
        bad:*|fallback:github) printf wrong > "$target" ;;
        fallback:cnb) return 22 ;;
        resume:github)
            if [[ $args == *--continue-at* ]]; then
                printf fied >> "$target"
            else
                printf veri > "$target"
                return 18
            fi ;;
        *) printf verified > "$target" ;;
    esac
}
download_runtime "$3" "$4" archive
"""
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script, "_", HELPER, scenario, NAME, DIGEST],
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
        text=True,
    )


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("fastest", ["github"]),
        ("missing", ["cnb"]),
        ("resume", ["github", "github"]),
        ("fallback", ["github", "cnb", "origin"]),
        ("offline", ["origin"]),
        ("bad", ["github", "cnb", "origin"]),
    ],
)
def test_runtime_mirrors(tmp_path, scenario, expected):
    result = download(tmp_path, scenario)
    assert (tmp_path / "order").read_text().splitlines() == expected
    calls = (tmp_path / "calls").read_text().splitlines()
    assert len(calls) == 3 + len(expected)
    for line in calls:
        assert "--proto =https --proto-redir =https --location" in line and NAME in line
        assert ("--max-time 5" in line) == ("--range 0-2097151" in line)
    assert not list(tmp_path.glob("archive.tmp.*"))
    if scenario == "bad":
        assert result.returncode and not (tmp_path / "archive").exists()
    else:
        assert not result.returncode, result.stderr
        assert (tmp_path / "archive").read_bytes() == b"verified"


@pytest.mark.parametrize("custom", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
def test_installer_keeps_custom_server_private(tmp_path, custom, legacy):
    template = (ROOT / "scripts/udocker/addnode.sh").read_text()
    body = template[template.index("downloader=tmp/install/") : template.index('step 4 "校验')]
    node = tmp_path / "tmp/install/new/src/llmpod/apps/node"
    script = (node if legacy else node / "native") / "runtime_download.sh"
    script.parent.mkdir(parents=True)
    script.write_text('download_runtime() { echo "mirrors $1"; }')
    base = "https://local.example" if custom else "https://llmpod.ai/src/download/node"
    result = subprocess.check_output(
        ["bash", "-eu", "-c", 'fetch() { echo "custom $1"; }\n' + body],
        cwd=tmp_path,
        env={"base": base, "runtime_id": DIGEST, "runtime_file": NAME},
        text=True,
    )
    assert result.strip() == ("custom " if custom else "mirrors ") + NAME
