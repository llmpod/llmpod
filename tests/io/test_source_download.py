"""Test the installed and embedded source downloader with three concurrent curl processes."""

import hashlib
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "llmpod/apps/node/native/source_download.sh"
NAME = "llmpod-node-26.12.23-beta-src.tar.gz"
DIGEST = hashlib.sha256(b"verified").hexdigest()
CURL = r"""#!/bin/bash
set -eu
[[ "$*" == *"--proto =https --proto-redir =https --location"* ]]
[[ "$*" == *"--max-filesize 67108864"* ]]
[[ "$*" == *"--cacert test-ca"* ]]
args="$*"
while [[ $1 != --output ]]; do shift; done
dest=$2
case "$3" in
    "https://github.com/llmpod/llmpod/releases/download/node-source/$NAME") host=github ;;
    "https://cnb.cool/btpanel/llmpod/-/releases/download/node-source/$NAME") host=cnb ;;
    "https://llmpod.ai/src/download/node/$NAME") host=origin ;;
    *) exit 55 ;;
esac
echo $$ > "$host.pid"
# Fail if the helper serializes requests.
until [[ -s github.pid && -s cnb.pid && -s origin.pid ]]; do sleep 0.01; done
case "$SCENARIO:$host" in
    stale:cnb|failed:cnb) printf stale > "$dest" ;;
    stale:github|failed:github) exit 22 ;;
    stale:origin) sleep 0.3; printf verified > "$dest" ;;
    failed:origin) printf partial > "$dest"; exit 18 ;;
    resume:origin|restart:origin)
        if [[ ! -f partial ]]; then
            touch partial
            printf veri > "$dest"
            exit 18
        elif [[ "$args" == *"--continue-at -"* ]]; then
            [[ $SCENARIO == resume ]] || exit 33
            printf fied >> "$dest"
        else
            [[ $SCENARIO == restart && ! -e $dest ]]
            printf verified > "$dest"
        fi ;;
    resume:*|restart:*) exit 22 ;;
    fastest:github) printf verified > "$dest" ;;
    fastest:*) exec sleep 15 ;;
esac
"""


@pytest.mark.parametrize("scenario", ["stale", "failed", "fastest", "resume", "restart"])
@pytest.mark.parametrize("embedded", [True, False])
def test_race_sources(tmp_path, scenario, embedded):
    curl = tmp_path / "curl"
    curl.write_text(CURL)
    curl.chmod(0o755)
    dest = tmp_path / "tmp/install" / NAME
    dest.parent.mkdir(parents=True)
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        NAME=NAME,
        SCENARIO=scenario,
        LLMPOD_NODE_RELEASE_CA="test-ca",
    )
    if embedded:
        template = (ROOT / "scripts/udocker/addnode.sh").read_text()
        section = template[template.index("if [[ $base == https://llmpod.ai") : template.index('unpack "$code"')]
        script = section.replace("{{source_downloader}}", HELPER.read_text())
        env.update(base="https://llmpod.ai/src/download/node", code=NAME, sha=DIGEST)
        command = ["bash", "-eu", "-c", script]
    else:
        command = ["bash", HELPER, NAME, DIGEST, dest]
    result = subprocess.run(command, env=env, cwd=tmp_path, text=True, capture_output=True, timeout=5)
    if scenario == "failed":
        assert result.returncode and not dest.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert dest.read_bytes() == b"verified"
        assert ("GitHub" if scenario == "fastest" else "官网") in result.stderr
    assert not list(dest.parent.glob("*.tmp.*"))
    for host in ["github", "cnb", "origin"]:
        pid = int((tmp_path / f"{host}.pid").read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
