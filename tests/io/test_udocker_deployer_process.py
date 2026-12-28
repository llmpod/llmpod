"""Exercise the udocker deployer with local blobs and real detached processes."""

import asyncio
import sys

import pytest

from llmpod.apps.node.deployers.udocker import UDockerDeployer, _locked, _Run, _running
from llmpod.apps.node.engine_proxy import EngineProxyService
from llmpod.apps.node.exceptions import ContainerGone, TaskCancelled, TaskExecutionError
from llmpod.tunnel.schemas import DeploySpec
from llmpod.utils.docker_naming import LABEL_MANAGED, LABEL_NODE_ID, LABEL_ENGINE_PORT, LABEL_INSTANCE_ID
from _udocker_image import create_test_image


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
def hang():
    if os.environ.get("LLMPOD_TEST_HANG") == args[0]:
        (pathlib.Path(os.environ["UDOCKER_DIR"]) / "waiting").touch()
        time.sleep(60)

if args[0] == "create":
    root.mkdir(exist_ok=True)
    instance = root / str(uuid.uuid4())
    (instance / "ROOT").mkdir(parents=True)
    (instance / "container.json").write_text("{}")
    hang()
    (root / args[1].split("=", 1)[1]).symlink_to(instance.name)
elif args[0] == "setup":
    hang()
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


async def test_udocker_runs_and_reuses_versions_after_recreating_deployer(tmp_path, udocker_cli):
    repo = tmp_path / "repo"
    deployer = UDockerDeployer(repo_dir=repo, executable=udocker_cli)
    create_test_image(deployer.repo, "v1", b"first")
    create_test_image(deployer.repo, "v2", b"second")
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


@pytest.mark.parametrize("phase", ["create", "setup"])
@pytest.mark.parametrize("timeout", [False, True])
async def test_udocker_cancel_during_preparation(tmp_path, udocker_cli, monkeypatch, phase, timeout):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", executable=udocker_cli)
    create_test_image(deployer.repo, "v1", b"first")
    monkeypatch.setenv("LLMPOD_TEST_HANG", phase)
    spec = DeploySpec(name="llmpod-cancel", image="test/service:v1")
    cancel = asyncio.Event()
    task = asyncio.create_task(deployer.deploy(spec, cancel_event=cancel))
    async with asyncio.timeout(4):
        while not (deployer.repo / "waiting").exists():
            await asyncio.sleep(0.01)
        if timeout:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(task, 0.01)
        else:
            cancel.set()
            with pytest.raises(TaskCancelled):
                await task
        await deployer.stop(spec.name)
        assert await deployer.image_exists(spec.image)
    assert not list((deployer.repo / "containers").iterdir())
    assert not list(deployer.tmp_dir.glob("create-*"))
    assert not await deployer.list()


async def test_locked_workload_does_not_block_tunnel_or_monitor(tmp_path, udocker_cli):
    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", executable=udocker_cli)
    create_test_image(deployer.repo, "v1", b"first")
    spec = DeploySpec(
        name="online",
        image="test/service:v1",
        labels={LABEL_MANAGED: "true", LABEL_NODE_ID: "node", LABEL_ENGINE_PORT: "8123", LABEL_INSTANCE_ID: "engine"},
    )
    other = deployer.runtime_dir / "unpacking"
    other.mkdir()
    (other / "workload.json").write_text("{}")
    try:
        await deployer.deploy(spec)
        proxy = EngineProxyService(deployer, lambda: "node")
        async with _locked(other / "lock"), asyncio.timeout(1):
            assert (await proxy.resolve("engine")).port == 8123
            assert (await deployer.inspect(other.name)).Status == "created"
            assert len(await deployer.list()) == 2
    finally:
        await deployer.remove(spec.name, force=True)


@pytest.mark.parametrize("new_group", [False, True])
async def test_exited_engine_with_orphan_worker_is_not_live(tmp_path, new_group):
    deployer = UDockerDeployer(repo_dir=tmp_path)
    work = deployer.runtime_dir / "exited"
    work.mkdir()
    (work / "workload.json").write_text("{}")
    try:
        async with _locked(work / "lock") as lock:
            await deployer._launch(
                work,
                lock,
                [
                    sys.executable,
                    "-c",
                    f"import subprocess; subprocess.Popen(['sleep','60'], process_group={0 if new_group else -1}); "
                    "raise SystemExit(7)",
                ],
            )
        async with asyncio.timeout(3):
            while (run := _Run.model_validate_json((work / "run.json").read_bytes())).exit_code is None:
                await asyncio.sleep(0.02)
        assert _running(run)
        state = await deployer.inspect(work.name)
        assert not state.Running and state.ExitCode == 7
        assert not await deployer.list(all=False)
    finally:
        await deployer.stop(work.name)
    assert not _running(run)


async def test_decommission_removes_stopped_and_running_instances_only_for_this_node(tmp_path, udocker_cli):
    from llmpod.apps.node.agent_store import TaskStore
    from llmpod.apps.node.app import _finish_decommission
    from llmpod.apps.node.models import LocalTask

    deployer = UDockerDeployer(repo_dir=tmp_path / "repo", executable=udocker_cli)
    blob = create_test_image(deployer.repo, "v1", b"first")
    store = TaskStore(str(tmp_path / "node.db"))
    await store.init()
    await store.upsert(LocalTask("task", "START_INSTANCE", "INSTANCE", "one", "old", "PENDING"))
    await store.close()
    identity = tmp_path / "node_id"
    identity.write_text("old")
    (tmp_path / "decommission-pending").write_text("old")
    try:
        for name, owner in [("one", "old"), ("two", "old"), ("other", "new"), ("manual", None), ("unknown", "")]:
            labels = {LABEL_MANAGED: "true"} if owner is not None else {}
            if owner:
                labels[LABEL_NODE_ID] = owner
            await deployer.deploy(DeploySpec(name=name, image="test/service:v1", labels=labels))
            if name != "two":
                await deployer.stop(name)
        await _finish_decommission(deployer, store, identity)
        assert {row.name for row in await deployer.list()} == {"other", "manual", "unknown"}
        assert not identity.exists() and (tmp_path / "decommissioned").is_file()
        assert blob.read_bytes() == b"first"
        await store.init()
        assert not await store.list_all()
    finally:
        await store.close()
        for row in await deployer.list():
            await deployer.remove(row.name, force=True)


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


async def test_rebuild_reclaims_lost_alias_instance(tmp_path, udocker_cli):
    repo = tmp_path / "repo"
    deployer = UDockerDeployer(repo_dir=repo, executable=udocker_cli)
    create_test_image(deployer.repo, "v1", b"first")
    spec = DeploySpec(name="llmpod-orphan", image="test/service:v1")
    try:
        await deployer.deploy(spec)
        first = (await deployer.list())[0].id
        for alias in (repo / "containers").iterdir():
            if alias.is_symlink() and alias.readlink().name == first:
                alias.unlink()
        await deployer.deploy(spec)
        second = (await deployer.list())[0].id
        assert second != first
        assert not (repo / "containers" / first).exists()
        assert (await deployer.inspect(spec.name)).Running
        directories = [item.name for item in (repo / "containers").iterdir() if not item.is_symlink()]
        assert directories == [second]
    finally:
        await deployer.remove(spec.name, force=True)


async def test_ascend_proot_uses_platform_driver_and_runtime_mapping(tmp_path, udocker_cli, monkeypatch):
    from llmpod.apps.node.deployers import udocker
    from llmpod.config.ascend import ASCEND_DRIVER_MOUNTS, ascend_devices

    d = UDockerDeployer(repo_dir=tmp_path / "repo", executable=udocker_cli, exec_mode="P1")
    create_test_image(d.repo, "v1", b"first")
    spec = DeploySpec(
        image="test/service:v1",
        name="llmpod-cann",
        labels={"llmpod.ascend-uuids": '["ascend-host-9"]'},
        runtime="ascend",
        extra_devices=ascend_devices([0]),
        driver_mounts=ASCEND_DRIVER_MOUNTS,
        env={"ASCEND_VISIBLE_DEVICES": "0", "ASCEND_RT_VISIBLE_DEVICES": "0"},
    )
    driver = tmp_path / "Ascend/driver"
    (driver / "lib64").mkdir(parents=True)
    monkeypatch.setattr(udocker, "ASCEND_DRIVER", str(driver))
    monkeypatch.setenv("LD_PRELOAD", "/platform/libgomp.so.1")

    def selection(indices, uuids):
        assert uuids == ["ascend-host-9"]
        assert indices == [0]
        return {"ASCEND_VISIBLE_DEVICES": "9,8", "ASCEND_RT_VISIBLE_DEVICES": "1"}

    monkeypatch.setattr(udocker, "udocker_ascend_env", selection)
    assert d._env()["LD_PRELOAD"] == "/platform/libgomp.so.1"
    assert "LD_PRELOAD" not in d._env(pull=True)
    monkeypatch.setenv("LD_PRELOAD", "/other/preload.so:/platform/libgomp.so.1")
    assert d._env(pull=True)["LD_PRELOAD"] == "/other/preload.so"
    monkeypatch.delenv("LD_PRELOAD")
    work = d.runtime_dir / spec.name
    try:
        await d.deploy(spec)
        assert spec.env == {"ASCEND_VISIBLE_DEVICES": "0", "ASCEND_RT_VISIBLE_DEVICES": "0"}
        assert (work / "shm").is_dir()
        actual_env = (work / "env").read_text().splitlines()
        assert "ASCEND_VISIBLE_DEVICES=9,8" in actual_env
        assert "ASCEND_RT_VISIBLE_DEVICES=1" in actual_env
        argv, _ = d._run_command(spec, {"Entrypoint": ["bash"]}, work, "id")
        assert f"--volume={driver}:{driver}" in argv
        assert f"--volume={work}/shm:/dev/shm" in argv
        assert "--nvidia" not in argv
    finally:
        await d.remove(spec.name, force=True)
    assert not (work / "shm").exists()
    for override in (
        {"extra_devices": []},
        {"extra_devices": ascend_devices([0]) + ["/dev/other:/dev/other:rwm"]},
        {"gpus": [0]},
        {"privileged": True},
        {"driver_mounts": ["/tmp:/tmp:ro"]},
    ):
        with pytest.raises(TaskExecutionError):
            d._validate_spec(spec.model_copy(update=override))
