"""Exercise the udocker installer's terminal output without a network or Node."""

import os
from pathlib import Path
import subprocess

import pytest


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


def test_user_command_path_and_collisions():
    import tempfile

    template = (Path(__file__).resolve().parents[2] / "scripts/udocker/addnode.sh").read_text()
    helper = template[template.index("install_command() {") : template.index("install_command || printf")]
    # 始终以普通用户运行，隔离测试中的 HOME 和 PATH。
    with tempfile.TemporaryDirectory() as directory:
        uid = os.geteuid() or 65534
        if not os.geteuid():
            os.chown(directory, uid, -1)
        script = (
            helper
            + r"""
export LLMPOD_HOME="$HOME/first node"
mkdir -p "$LLMPOD_HOME/bin" "$HOME/bin"
target=$LLMPOD_HOME/bin/llmpod-node
printf '%s\n' '#!/bin/bash' 'realpath -e -- "$0"' > "$target"
chmod 755 "$target"
install_command
link="$HOME/.local/bin/llmpod-node"
test "$(readlink "$link")" = "$target"
install_command
unlink "$link"
export PATH="$HOME/bin:$PATH"
install_command
test "$(llmpod-node)" = "$target"
mkdir -p "$HOME/second/bin"
cp "$target" "$HOME/second/bin/"
LLMPOD_HOME="$HOME/second"
if install_command; then exit 1; fi
test "$(llmpod-node)" = "$target"
unlink "$HOME/bin/llmpod-node"
ln -s /nonexistent "$HOME/bin/llmpod-node"
if install_command; then exit 1; fi
test "$(readlink "$HOME/bin/llmpod-node")" = /nonexistent
"""
        )
        out = subprocess.check_output(
            ["bash", "-euo", "pipefail", "-c", script],
            env={"PATH": os.defpath, "HOME": directory},
            user=uid,
            cwd=directory,
            text=True,
        )
        assert "export PATH=" in out
        assert "保留原命令" in out


def test_uninstall_only_removes_link_to_this_install(tmp_path, monkeypatch):
    from llmpod.apps.node.native.cli import remove_programs

    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / "node"
    (home / "tmp").mkdir(parents=True)
    (home / "bin").mkdir()
    link = tmp_path / ".local/bin/llmpod-node"
    link.parent.mkdir(parents=True)
    link.symlink_to(home / "bin/llmpod-node")
    other = tmp_path / "bin/llmpod-node"
    other.parent.mkdir()
    other.symlink_to("/another/node/bin/llmpod-node")
    remove_programs(home, ["bin"])
    assert not link.is_symlink()
    assert other.is_symlink()


def _native_script():
    root = Path(__file__).resolve().parents[2] / "scripts"
    return (
        (root / "udocker/addnode.sh")
        .read_text()
        .replace("{{addnode_ui}}", (root / "addnode_ui.sh").read_text())
        .replace("{{node_ip}}", "")
        .replace("{{cluster_id}}", "1")
        .replace("{{network_mode}}", "direct")
    )


def test_unattended_addresses_are_checked_before_writing(tmp_path):
    script = _native_script().split("# New intermediate directories")[0] + "configure_installation\n"
    for address in ("", "not-an-ip", "127.0.0.1", "010.1.2.3", "::1", "192.0.2.8"):
        result = subprocess.run(
            ["bash", "-c", script],
            env={"PATH": os.defpath, "LLMPOD_HOME": str(tmp_path / "node"), "LLMPOD_NODE_ADVERTISE_IP": address},
            capture_output=True,
            text=True,
            timeout=5,
        )
        if address == "192.0.2.8":
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0 and "LLMPOD_NODE_ADVERTISE_IP" in result.stderr
    assert not (tmp_path / "node").exists()


def test_recovery_replaces_address_and_persists_private_ca(tmp_path):
    from llmpod.config.settings import Settings

    template = _native_script()
    script = template[
        template.index("save_install_config() {") : template.index("\nif [[ -x $entry && $refresh != 1 &&")
    ]
    (tmp_path / "data").mkdir()
    ca = tmp_path / "private ca.pem"
    ca.touch()
    env = {
        "PATH": os.defpath,
        "LLMPOD_NODE_RELEASE_CA": str(ca),
        "LLMPOD_INSTALL_IP": "192.0.2.9",
        "LLMPOD_INSTALL_MODE": "direct",
        "LLMPOD_INSTALL_NAME": "first",
        "LLMPOD_INSTALL_CPU": "1",
        "model_store_dir": "/models",
        "repo": "/repo",
    }
    config = tmp_path / ".env"
    subprocess.run(["bash", "-eu", "-c", script + "\nwrite_config"], env=env, cwd=tmp_path, check=True)
    assert Settings(_env_file=config).node_release_ca == str(ca)
    (tmp_path / "data/node_id").write_text("original")
    env.pop("LLMPOD_NODE_RELEASE_CA")
    env.update(LLMPOD_INSTALL_IP="192.0.2.10", LLMPOD_INSTALL_MODE="tunnel", LLMPOD_INSTALL_NAME="second")
    subprocess.run(["bash", "-eu", "-c", script + "\nwrite_config"], env=env, cwd=tmp_path, check=True)
    saved = config.read_text().splitlines()
    assert f"LLMPOD_NODE_RELEASE_CA={ca}" in saved
    assert [line for line in saved if line.startswith("LLMPOD_NODE_ADVERTISE_IP=")] == [
        "LLMPOD_NODE_ADVERTISE_IP=192.0.2.10"
    ]
    assert "LLMPOD_NODE_NETWORK_MODE=direct" in saved and "LLMPOD_NODE_NAME=first" in saved


def test_existing_writable_models_need_space(tmp_path):
    template = _native_script()
    script = template[template.index("check_fs() (") : template.index("export LLMPOD_REPROBE")]
    models = tmp_path / "models"
    models.mkdir()
    result = subprocess.run(
        [
            "bash",
            "-eu",
            "-c",
            script + '\ndf() { echo "disk 1 1 0"; }\npath_error() { echo "$*"; exit 84; }\ncheck_filesystems',
        ],
        env={"PATH": os.defpath, "model_store_dir": str(models), "repo": str(tmp_path / "images")},
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 84
    assert str(models) in result.stdout and "空间不足" in result.stdout


def test_unsupported_image_filesystem_returns_to_menu():
    import shutil
    import tempfile

    import pytest

    if not shutil.which("script"):
        pytest.skip("需要 script 命令模拟终端")
    with tempfile.TemporaryDirectory() as directory:
        uid = os.geteuid() or 65534
        if not os.geteuid():
            os.chown(directory, uid, -1)
        work = Path(directory)
        (work / "install").write_text(_native_script())
        for name, body in {
            "ln": "exit 1",
            "curl": "exit 22",
            "ip": "echo '2: eth0 inet 192.0.2.8/24 scope global eth0'",
            "nvidia-smi": "echo 'GPU, 2048, 1'",
        }.items():
            binary = work / name
            binary.write_text("#!/bin/sh\n" + body)
            binary.chmod(0o755)
        result = subprocess.run(
            ["script", "-qe", "-c", "bash install", "/dev/null"],
            input="\n1q",
            text=True,
            capture_output=True,
            env={"HOME": directory, "PATH": f"{directory}:{os.defpath}", "LLMPOD_HOME": str(work / "node")},
            cwd=directory,
            user=uid,
            timeout=8,
        )
        assert result.returncode == 1, result.stdout
        assert "不支持软链接" in result.stdout and "请修改目录" in result.stdout
        assert result.stdout.count("2/4  确认配置") >= 2
        assert not (work / "node/.env").exists()
        assert not list(work.rglob(".llmpod-check.*"))


@pytest.mark.parametrize("mount,expected", [("/var/lib/docker/overlay2/abc/merged", "docker"), ("/", "udocker")])
def test_auto_installer_only_considers_container_mounts_at_root(tmp_path, mount, expected):
    script = Path("scripts/addnode_auto.sh").read_text()
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(f"1 2 0:3 / {mount} rw - overlay overlay rw,lowerdir=/var/lib/docker/overlay2/abc/diff\n")
    for path in ("/.dockerenv", "/run/.containerenv", "/proc/1/cgroup"):
        script = script.replace(path, "/dev/null")
    script = script.replace("/proc/1/mountinfo", str(mountinfo))
    script = script.replace("{{docker_script}}", "echo docker").replace("{{native_script}}", "echo udocker")
    for cmd, body in (("docker", "[[ $1 == info ]]"), ("systemd-detect-virt", "exit 1")):
        binary = tmp_path / cmd
        binary.write_text("#!/bin/bash\n" + body + "\n")
        binary.chmod(0o755)
    env = dict(PATH=f"{tmp_path}:/usr/bin:/bin", LLMPOD_HOME=str(tmp_path), LLMPOD_BOOTSTRAP_ASSUME_YES="1")
    result = subprocess.run(["bash"], input=script, env=env, capture_output=True, text=True, check=True)
    assert result.stdout.splitlines()[-1] == expected
