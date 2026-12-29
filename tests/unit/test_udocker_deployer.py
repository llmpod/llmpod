"""udocker 本地镜像校验、读取锁与启动参数。"""

import asyncio
import os
import platform

import pytest

from llmpod.apps.node.deployers.udocker import UDockerDeployer, _locked
from llmpod.apps.node.exceptions import TaskExecutionError
from llmpod.config.settings import settings
from llmpod.tunnel.schemas import DeploySpec
from _udocker_image import create_test_image


async def test_udocker_checks_missing_or_changed_blob(tmp_path):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo")
    blob = create_test_image(deployer.repo, "v1", b"original")
    assert await deployer.image_exists("test/service:v1")
    blob.write_bytes(b"corrupt!")
    assert not await deployer.image_exists("test/service:v1")
    blob.unlink()
    assert not await deployer.image_exists("test/service:v1")


@pytest.mark.parametrize("cpu", ["x86_64", "aarch64"])
def test_udocker_p2_binds_the_prepared_root_at_its_proc_maps_path(tmp_path, monkeypatch, cpu):
    monkeypatch.setattr(platform, "machine", lambda: cpu)
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", exec_mode="P2")
    instance_id = "f0014bab-7834-39a0-872b-5d8c382cc70a"
    instance = deployer.repo / "containers" / instance_id
    root = instance / "ROOT"
    root.mkdir(parents=True)
    (instance / "container.json").write_text("{}")
    (instance / "execmode").write_text("P2")

    driver_dir = root / f"usr/lib/{cpu}-linux-gnu"
    driver_dir.mkdir(parents=True)
    (driver_dir / "libcuda.so.1").touch()
    (instance / "nvidia").touch()

    spec = DeploySpec(name="llmpod-p2", image="test/service:v1", gpus=[0])
    config = {"Entrypoint": ["python3"], "Env": ["LD_LIBRARY_PATH=/usr/local/cuda/lib64"]}
    command, env = deployer._run_command(spec, config, tmp_path, instance_id)

    assert deployer._instance_ready(instance_id, nvidia=True)
    assert f"--volume={root}:{root}" in command
    assert env["LD_LIBRARY_PATH"] == f"/usr/local/cuda/lib64:/usr/lib/{cpu}-linux-gnu"


async def test_image_exists_is_not_blocked_by_pull_or_image_locks(tmp_path):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo")
    create_test_image(deployer.repo, "v1", b"first")
    async with _locked(deployer._image_lock_path("test/service:v1")), asyncio.timeout(1):
        assert await deployer.image_exists("test/service:v1")
    async with _locked(deployer.state_dir / "pull.lock"), asyncio.timeout(1):
        assert await deployer.image_exists("test/service:v1")


@pytest.fixture
def image_repo(tmp_path, monkeypatch):
    identity = tmp_path / "node_id"
    identity.write_text("node-a")
    monkeypatch.setattr(settings, "node_id_file", str(identity))
    monkeypatch.setattr(settings, "node_id", "")
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo")
    calls = []

    async def cli(self, command, image, **kwargs):
        calls.append((command, image))
        name, tag = image.split(":")
        directory = self.repo / "repos" / name / tag
        if command == "pull":
            create_test_image(self.repo, tag, b"download")
            # udocker 1.3.17 写入相对链接，rmi 按标签所在目录解析。
            for link in directory.glob("sha256:*"):
                target = link.readlink()
                link.unlink()
                link.symlink_to(os.path.relpath(target, directory))
        elif command == "rmi":
            directory.rename(tmp_path / "removed")
        else:
            pytest.fail(command)

    monkeypatch.setattr(UDockerDeployer, "_cli", cli)
    return deployer, calls


async def test_remove_only_verified_new_downloads_for_this_node(image_repo):
    deployer, calls = image_repo
    create_test_image(deployer.repo, "manual", b"import")
    await deployer.pull_image("test/service:manual")
    await deployer.pull_image("test/service")
    await deployer.pull_image("test/service:latest")
    restarted = UDockerDeployer(repo_dir=deployer.repo)
    assert await restarted.remove_downloaded_images("node-b") == (0, 0)
    assert await restarted.remove_downloaded_images("node-a") == (1, 0)
    assert await restarted.remove_downloaded_images("node-a") == (0, 0)
    assert calls == [("pull", "test/service:latest"), ("rmi", "test/service:latest")]
    assert await restarted.image_exists("test/service:manual")


@pytest.mark.parametrize(
    "reason", ["manifest", "link", "layer", "tag", "repo", "PROTECT", "unknown", "manual", "error"]
)
async def test_keep_risky_image_on_decommission(image_repo, reason, tmp_path, monkeypatch):
    deployer, calls = image_repo
    await deployer.pull_image("test/service:v1")
    tag = deployer.repo / "repos/test/service/v1"
    if reason == "manifest":
        (tag / "manifest").write_bytes((tag / "manifest").read_bytes() + b" ")
    elif reason == "link":
        link = next(tag.glob("sha256:*"))
        link.unlink()
        link.symlink_to(tmp_path / "node_id")
    elif reason == "layer":
        next(tag.glob("sha256:*")).write_bytes(b"replaced")
    elif reason in ("tag", "repo"):
        directory = tag if reason == "tag" else deployer.repo / "repos"
        directory.rename(tmp_path / "other")
        directory.symlink_to(tmp_path / "other")
    elif reason == "manual":
        (deployer.repo / "containers" / "manual").mkdir(parents=True)
    elif reason == "error":

        async def fail(*args):
            raise TaskExecutionError("rmi failed")

        monkeypatch.setattr(deployer, "_cli", fail)
    else:
        (tag / reason).touch()
    assert await deployer.remove_downloaded_images("node-a") == (0, 1)
    assert calls == [("pull", "test/service:v1")]
    assert (tag / "TAG").is_file()


async def test_image_cleanup_skips_busy_or_redirected_locks(image_repo, tmp_path):
    deployer, calls = image_repo
    await deployer.pull_image("test/service:v1")
    download_lock = deployer.repo / "layers/.llmpod-download.lock"
    for lock in (deployer.state_dir / "pull.lock", deployer._image_lock_path("test/service:v1"), download_lock):
        async with _locked(lock), asyncio.timeout(1):
            assert await deployer.remove_downloaded_images("node-a") == (0, 1)
    download_lock.unlink()
    download_lock.symlink_to(tmp_path / "other")
    assert await deployer.remove_downloaded_images("node-a") == (0, 1)
    assert not (tmp_path / "other").exists()
    assert calls == [("pull", "test/service:v1")]


async def test_image_ownership_record_failure_does_not_fail_pull(image_repo, monkeypatch):
    deployer, calls = image_repo

    def fail(*args):
        raise OSError("read-only")

    monkeypatch.setattr("llmpod.apps.node.deployers.udocker._write_json", fail)
    await deployer.pull_image("test/service:v1")
    assert await deployer.image_exists("test/service:v1")
    assert await deployer.remove_downloaded_images("node-a") == (0, 0)
    assert calls == [("pull", "test/service:v1")]
