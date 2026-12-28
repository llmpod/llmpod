"""udocker 本地镜像校验、读取锁与启动参数。"""

import asyncio
import platform

import pytest

from llmpod.apps.node.deployers.udocker import UDockerDeployer, _locked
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
