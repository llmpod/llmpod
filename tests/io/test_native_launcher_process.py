"""独立启动入口、文件锁及后台进程。"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

from llmpod.apps.node import native_launcher
from llmpod.apps.node.native_launcher import Installation
from _native_installation import make_installation


@pytest.mark.parametrize("dedicated", [False, True])
def test_cli_distinguishes_installation_named_runtime_from_dedicated_entry(dedicated):
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        base.chmod(0o755)
        home = base if dedicated else base / "runtime"
        entry = base / "runtime/bin"
        entry.mkdir(parents=True)
        if dedicated:
            (home / "bin").mkdir()
            (home / "bin/.dedicated").touch()
        (home / ".env").touch()
        launcher = entry / "llmpod-node"
        shutil.copy(Path(__file__).parents[2] / "scripts/udocker/llmpod-node", launcher)
        python = home / "runtime/python/bin/python3"
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\necho "$LLMPOD_HOME"\n')
        python.chmod(0o755)

        # Exercise the unprivileged entry even when pytest runs as root.
        def invoke(path):
            return subprocess.run(
                [launcher, "version"],
                user=os.geteuid() or 65534,
                env={"PATH": os.defpath, "LLMPOD_HOME": str(path)},
                capture_output=True,
                text=True,
            )

        result = invoke(home)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == str(home)
        assert invoke(entry).returncode != 0


def test_background_start_transfers_lock_and_detaches(tmp_path, monkeypatch):
    install = make_installation(tmp_path)
    monkeypatch.setattr(Installation, "prepare", lambda self: None)
    monkeypatch.setenv("LLMPOD_HOME", str(install.home))
    monkeypatch.setattr(sys, "argv", ["launcher.py", "start"])
    # Keep the inherited lock in a real child without starting a network client.
    spawn = subprocess.Popen
    children = []

    def spawn_probe(args, **kwargs):
        assert args[-2] == "background" and kwargs["pass_fds"] == (int(args[-1]),)
        probe = "import time; print('detached', flush=True); time.sleep(30)"
        children.append(spawn([sys.executable, "-c", probe], **kwargs))
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", spawn_probe)
    try:
        native_launcher.main()
        (child,) = children
        assert os.getsid(child.pid) == child.pid
        assert (install.home / "logs/node.log").is_file()
        with pytest.raises(SystemExit, match="already running"):
            native_launcher.main()
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=5)
