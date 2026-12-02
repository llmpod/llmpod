"""Exercise the udocker deployer with local blobs and real detached processes."""

import asyncio
import hashlib
import json
import platform

import pytest

from llmpod.apps.node.deployers.udocker import UDockerDeployer
from llmpod.apps.node.exceptions import ContainerGone, TaskCancelled, TaskExecutionError
from llmpod.tunnel.schemas import DeploySpec


def _image(repo, tag: str, data: bytes):
    layers = repo / "layers"
    image = repo / "repos" / "test" / "service" / tag
    layers.mkdir(exist_ok=True)
    image.mkdir(parents=True)
    (image / "TAG").touch()
    (image / "v2").touch()

    def blob(content: bytes):
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        path = layers / digest
        path.write_bytes(content)
        (image / digest).symlink_to(path)
        return {"digest": digest, "size": len(content)}, path

    architecture = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    config, _ = blob(
        json.dumps(
            {
                "os": "linux",
                "architecture": architecture,
                "config": {"Entrypoint": ["fake-engine"]},
            }
        ).encode()
    )
    layer, path = blob(data)
    (image / "manifest").write_text(json.dumps({"config": config, "layers": [layer]}))
    return path


@pytest.fixture
def udocker_cli(tmp_path):
    executable = tmp_path / "udocker"
    executable.write_text("""#!/usr/bin/env python3
import os
import pathlib
import shutil
import sys
import time
import uuid

args = sys.argv[1:]
root = pathlib.Path(os.environ["UDOCKER_CONTAINERS"])
if args[0] == "create":
    time.sleep(float(os.environ.get("LLMPOD_TEST_CREATE_DELAY", "0")))
    root.mkdir(exist_ok=True)
    instance = root / str(uuid.uuid4())
    (instance / "ROOT").mkdir(parents=True)
    (instance / "container.json").write_text("{}")
    (root / args[1].split("=", 1)[1]).symlink_to(instance.name)
elif args[0] == "setup":
    instance = root / args[-1]
    (instance / "execmode").write_text(args[1].split("=", 1)[1])
    (instance / "root.path").write_text(str(instance / "ROOT"))
elif args[0] == "run":
    env = pathlib.Path(args[4].split("=", 1)[1]).read_text()
    print(f"{args[5]} {' '.join(args[6:])} {env.strip()}", flush=True)
    time.sleep(60)
elif args[0] == "rm":
    instance_id = args[-1]
    for alias in root.iterdir():
        if alias.is_symlink() and alias.readlink().name == instance_id:
            alias.unlink()
    shutil.rmtree(root / instance_id)
else:
    sys.exit(1)
""")
    executable.chmod(0o700)
    return str(executable)


async def test_udocker_checks_missing_or_changed_blob(tmp_path, udocker_cli):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", executable=udocker_cli)
    blob = _image(deployer.repo, "v1", b"original")
    assert await deployer.image_exists("test/service:v1")
    blob.write_bytes(b"corrupt!")
    assert not await deployer.image_exists("test/service:v1")
    blob.unlink()
    assert not await deployer.image_exists("test/service:v1")


async def test_udocker_runs_and_reuses_versions_after_recreating_deployer(tmp_path, udocker_cli):
    repo = tmp_path / "repo"
    deployer = UDockerDeployer(repo_dir=repo, executable=udocker_cli)
    _image(deployer.repo, "v1", b"first")
    _image(deployer.repo, "v2", b"second")
    spec = DeploySpec(
        name="llmpod-example",
        image="test/service:v1",
        args=["--port", "43210"],
        env={"BENCH": "yes"},
        labels={"deployment": "test"},
    )
    try:
        await deployer.deploy(spec)
        first = (await deployer.list(["deployment=test"]))[0].id

        deployer = UDockerDeployer(repo_dir=repo, executable=udocker_cli)
        assert (await deployer.inspect(spec.name)).Running
        for _ in range(100):
            if f"{first} fake-engine --port 43210 BENCH=yes" in await deployer.logs(spec.name):
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail(await deployer.logs(spec.name))

        await deployer.stop(spec.name)
        assert (await deployer.inspect(spec.name)).Status == "exited"
        assert await deployer.list(all=False) == []
        assert "BENCH=yes" in await deployer.logs(spec.name)
        await deployer.deploy(spec.model_copy(update={"image": "test/service:v2"}))
        second = (await deployer.list())[0].id
        assert first != second
        await deployer.deploy(spec)
        assert (await deployer.list())[0].id == first
        with pytest.raises(TaskExecutionError, match="仍在运行"):
            await deployer.remove(spec.name)
    finally:
        await deployer.remove(spec.name, force=True)

    with pytest.raises(ContainerGone):
        await deployer.inspect(spec.name)
    assert not list((repo / "containers").iterdir())


async def test_udocker_cancel_during_create_removes_new_instance(tmp_path, udocker_cli, monkeypatch):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", executable=udocker_cli)
    _image(deployer.repo, "v1", b"first")
    monkeypatch.setenv("LLMPOD_TEST_CREATE_DELAY", "0.2")
    spec = DeploySpec(name="llmpod-cancel", image="test/service:v1")
    cancel = asyncio.Event()
    task = asyncio.create_task(deployer.deploy(spec, cancel_event=cancel))
    path = deployer.runtime_dir / spec.name / "workload.json"
    for _ in range(100):
        if path.is_file():
            break
        await asyncio.sleep(0.01)
    else:
        pytest.fail("udocker create did not begin")
    cancel.set()
    with pytest.raises(TaskCancelled):
        await task
    assert not list((deployer.repo / "containers").iterdir())
    assert not (deployer.runtime_dir / spec.name / "run.json").exists()


async def test_udocker_setup_distinguishes_optional_graphics_dirs_from_cuda_errors(tmp_path):
    executable = tmp_path / "udocker"
    executable.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' 'Error: creating nvidia dir /work/image/ROOT/etc/vulkan/icd.d'\n"
        "printf '%s\\n' 'Error: creating nvidia dir /work/image/ROOT/etc/OpenCL/vendors'\n"
        'if [ "$2" = driver-missing ]; then\n'
        "  printf '%s\\n' 'Error: host nvidia libraries not found'\n"
        "fi\n"
    )
    executable.chmod(0o700)
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", executable=str(executable))

    assert "vulkan" in await deployer._cli("setup", "driver-ready")
    with pytest.raises(TaskExecutionError, match="host nvidia libraries not found"):
        await deployer._cli("setup", "driver-missing")


def test_udocker_p2_binds_the_prepared_root_at_its_proc_maps_path(tmp_path):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", exec_mode="P2")
    instance_id = "f0014bab-7834-39a0-872b-5d8c382cc70a"
    instance = deployer.repo / "containers" / instance_id
    root = instance / "ROOT"
    root.mkdir(parents=True)
    (instance / "container.json").write_text("{}")
    (instance / "execmode").write_text("P2")

    driver_dir = root / "usr/lib/x86_64-linux-gnu"
    driver_dir.mkdir(parents=True)
    (driver_dir / "libcuda.so.1").touch()
    (instance / "nvidia").touch()

    spec = DeploySpec(name="llmpod-p2", image="test/service:v1", gpus=[0])
    config = {"Entrypoint": ["python3"], "Env": ["LD_LIBRARY_PATH=/usr/local/cuda/lib64"]}
    command, env = deployer._run_command(spec, config, tmp_path, instance_id)

    assert deployer._instance_ready(instance_id, nvidia=True)
    assert f"--volume={root}:{root}" in command
    assert env["LD_LIBRARY_PATH"] == "/usr/local/cuda/lib64:/usr/lib/x86_64-linux-gnu"
