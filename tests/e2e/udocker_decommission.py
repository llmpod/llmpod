"""Offline check, invoked inside the test container by udocker_users.sh."""

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from unittest.mock import AsyncMock, patch

import websockets

from llmpod.apps.node.deployers.udocker import UDockerDeployer
from llmpod.apps.node.executors.ensure_model import EnsureModelExecutor
from llmpod.apps.node.models import LocalTask
from llmpod.apps.node.native.state import runtime_arch
from llmpod.tunnel.schemas.cleanup import NodeCleanupReport
from llmpod.tunnel.schemas import MANIFEST_FILE_NAME, DeploySpec
from llmpod.utils.docker_naming import LABEL_MANAGED, LABEL_NODE_ID


def local_image(repo, tag="v1"):
    """Build a tiny image from the fixture container without a registry or Docker socket."""
    image = repo / "repos/test/reader" / tag
    image.mkdir(parents=True)
    (image / "TAG").touch()
    (image / "v2").touch()

    def blob(content):
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        path = repo / "layers" / digest
        path.write_bytes(content)
        (image / digest).symlink_to(os.path.relpath(path, image))
        return {"digest": digest, "size": len(content)}

    arch = runtime_arch()
    cpu = "aarch64" if arch == "arm64" else "x86_64"
    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode="w:gz", dereference=True) as archive:
        for path in (
            "bin/cat",
            "lib/ld-linux-aarch64.so.1" if arch == "arm64" else "lib64/ld-linux-x86-64.so.2",
            f"lib/{cpu}-linux-gnu/libc.so.6",
            "etc/passwd",
            "etc/group",
        ):
            archive.add("/" + path, arcname=path)
    config = {"os": "linux", "architecture": arch, "config": {"WorkingDir": "/", "Entrypoint": ["/bin/cat"]}}
    manifest = {"config": blob(json.dumps(config).encode()), "layers": [blob(layer.getvalue())]}
    (image / "manifest").write_text(json.dumps(manifest))


async def wait_for(predicate):
    while not predicate():
        await asyncio.sleep(0.1)


async def prepare_downloads(deployer, node_id, *, shared=True):
    async def offline_model(payload, secrets, directory, report, cancel_event):
        directory.mkdir(exist_ok=True)
        (directory / "config.json").write_text("{}")
        (directory / "model.safetensors").write_bytes(b"test")
        (directory / MANIFEST_FILE_NAME).write_text(json.dumps({"files": ["config.json", "model.safetensors"]}))

    task = LocalTask("download", "ENSURE_MODEL", "MODEL_PLACEMENT", f"model:7:{node_id}", node_id, "PENDING")
    task.payload = {
        "model_id": 7,
        "source": "modelscope",
        "source_kind": "transformers_folder",
        "local_dir": "/data/models/owned",
    }
    executor = EnsureModelExecutor(downloader=offline_model, min_free_gb=0)
    with patch.dict(os.environ, LLMPOD_HOME=os.getcwd(), LLMPOD_NATIVE_LAUNCHER="1"):
        await executor.execute(task, None, AsyncMock(), asyncio.Event())
    assert Path("data/downloaded-model-7.json").exists()
    if shared:
        Path("models/owned/notes").write_text("keep")
    # Stand in for registry traffic. Keep the actual ownership tracking and udocker rmi.
    cli = deployer._cli

    async def offline_pull(command, image, **kwargs):
        assert command == "pull"
        if shared:
            await cli("tag", "test/reader:v1", image)
        else:
            local_image(deployer.repo, "download")

    with patch.object(deployer, "_cli", offline_pull):
        await deployer.pull_image("test/reader:download")
    assert await deployer.image_exists("test/reader:download")


async def main():
    dedicated = Path("bin/.dedicated").exists()
    deployer = UDockerDeployer(repo_dir="udocker", exec_mode="P2")
    local_image(deployer.repo)
    identity = Path("data/node_id")
    old = identity.read_text().strip()
    await prepare_downloads(deployer, old)
    spec = DeploySpec(
        name="reader",
        image="test/reader:download",
        args=["/data/models/owned/model.safetensors"],
        volumes={"/data/models": "/data/models"},
        labels={LABEL_MANAGED: "true", LABEL_NODE_ID: old},
    )
    await deployer.deploy(spec)
    while (await deployer.inspect(spec.name)).Running:
        await asyncio.sleep(0.1)
    output = await deployer.logs(spec.name)
    assert "test" in output.splitlines(), output
    assert (await deployer.inspect(spec.name)).ExitCode == 0
    print("udocker create, setup, run and model mount OK", flush=True)

    registered = asyncio.Event()
    uninstalled = asyncio.Event()

    async def manager(ws):
        hello = json.loads(await ws.recv())
        assert hello["method"] == "$hello"
        params = hello["params"]
        if "node_id" in params:
            assert params["node_id"] == old
            await ws.send(json.dumps({"method": "$register_ack", "params": {"node_id": old}}))
            assert "udocker_uninstall" in params["info"]["capabilities"]
            command = {"request": "test-retire"}
            expected = {"request": "test-retire", "cleaned": True}
            if not dedicated:
                assert "udocker_cleanup" in params["info"]["capabilities"]
                command["cleanup"] = {
                    "node_id": old,
                    "model_dirs": {"7": "/data/models/owned", "8": "/data/models/test"},
                    "images": True,
                }
                expected["cleanup"] = NodeCleanupReport(
                    models_removed=1, models_retained=1, images_removed=1
                ).model_dump()
            await ws.send(json.dumps({"method": "$node_decommission", "params": command}))
            async for frame in ws:
                message = json.loads(frame)
                if message.get("method") == "$node_decommission_ack":
                    assert message["params"] == expected, message["params"]
                    uninstalled.set()
                    break
        else:
            assert params["bootstrap_token"] == "new-test-token"
            await ws.send(json.dumps({"method": "$register_ack", "params": {"node_id": "new"}}))
            registered.set()
        await ws.wait_closed()

    async with websockets.serve(manager, "127.0.0.1", 18765):
        url = "ws://127.0.0.1:18765/ws/node"
        env = Path(".env")
        env.write_text(env.read_text().replace("ws://127.0.0.1:1/ws/node", url) + "LLMPOD_LOG_LEVEL=INFO\n")
        subprocess.run(["llmpod-node", "start"], check=True)
        await uninstalled.wait()
        assert Path("data/decommissioned").exists()
        assert not Path("src").exists() and not Path("runtime").exists()
        if dedicated:
            assert Path("bin/llmpod-node").stat().st_uid == 0
        else:
            assert not Path("bin").exists()
        assert "LLMPOD_NODE_TOKEN=" not in env.read_text() and "BOOTSTRAP_TOKEN=" not in env.read_text()
        assert not identity.exists() and not await deployer.list()
        assert not list((deployer.repo / "containers").iterdir())
        assert await deployer.image_exists("test/reader:v1")
        assert await deployer.image_exists(spec.image) is dedicated
        assert Path("models/owned/model.safetensors").exists() is dedicated
        assert Path("models/owned/notes").read_text() == "keep"
        assert Path("models/test").read_text().strip() == "model"
        print("Default retention OK" if dedicated else "Optional model and image cleanup OK", flush=True)
        await asyncio.to_thread(subprocess.run, ["flock", "-w", "5", "data/launcher.lock", "true"], check=True)
        script = Path("/fixture/install").read_text().replace("ws://127.0.0.1:1/ws/node", url)
        script = script.replace("BOOTSTRAP_TOKEN=test-only", "BOOTSTRAP_TOKEN=new-test-token")
        subprocess.run(["bash"], input=script, text=True, check=True, env=os.environ | {"LLMPOD_HOME": os.getcwd()})
        await registered.wait()
        await wait_for(lambda: identity.exists() and identity.read_text() == "new")
        assert "LLMPOD_LOG_LEVEL=INFO" in env.read_text()
        await asyncio.to_thread(subprocess.run, ["llmpod-node", "stop"], check=True)
        print("WS decommission and fresh registration OK")


async def purge(*, fresh):
    home = Path.cwd()
    dedicated = Path("bin/.dedicated").is_file()
    identity = Path("data/node_id")
    node_id = "fresh" if fresh else identity.read_text().strip()
    sockets = asyncio.Queue()

    async def manager(ws):
        await sockets.put(ws)
        await ws.wait_closed()

    async def register(new_id, *, new):
        ws = await sockets.get()
        hello = json.loads(await ws.recv())
        assert hello["method"] == "$hello"
        params = hello["params"]
        assert "udocker_purge" in params["info"]["capabilities"]
        if new:
            assert not params.get("node_id") and params["bootstrap_token"]
        else:
            assert params["node_id"] == new_id
        await ws.send(json.dumps({"method": "$register_ack", "params": {"node_id": new_id}}))
        await wait_for(lambda: identity.exists() and identity.read_text().strip() == new_id)
        return ws

    async with websockets.serve(manager, "127.0.0.1", 18765):
        url = "ws://127.0.0.1:18765/ws/node"
        env = Path(".env")
        if fresh:
            assert not identity.exists() and not dedicated
            env.write_text(env.read_text().replace("ws://127.0.0.1:1/ws/node", url))
        subprocess.run(["llmpod-node", "start"], check=True)
        ws = await register(node_id, new=fresh)
        models = {}
        if fresh:
            deployer = UDockerDeployer(repo_dir="udocker", exec_mode="P2")
            await prepare_downloads(deployer, node_id, shared=False)
            models["7"] = "/data/models/owned"
        command = {
            "request": "test-purge",
            "cleanup": {"node_id": node_id, "model_dirs": models, "images": True, "purge": True},
        }
        await ws.send(json.dumps({"method": "$node_decommission", "params": command}))
        async for frame in ws:
            message = json.loads(frame)
            if message.get("method") == "$node_decommission_ack":
                ack = message["params"]
                assert ack["request"] == command["request"] and ack["cleaned"] is True, ack
                report = NodeCleanupReport.model_validate(ack["cleanup"])
                break
        else:
            raise AssertionError("WS closed before the purge acknowledgement")
        await ws.wait_closed()
        # The background guardian writes its final state after the worker sends the ACK.
        if fresh:
            assert report == NodeCleanupReport(models_removed=1, images_removed=1), report
            await wait_for(lambda: not home.exists())
            assert not (Path.home() / ".local/bin/llmpod-node").is_symlink()
            print("Purge removed downloaded model, image, guardian and install directory", flush=True)
            return

        assert report.warnings, report
        await wait_for(lambda: not Path("data/guardian.json").exists() and not Path("data/node.sock").exists())
        assert Path("data/decommissioned").is_file() and Path("data/launcher.lock").is_file()
        assert not env.exists() and not identity.exists()
        assert not Path("logs/node.log").exists(), report
        assert not Path("udocker/lib/VERSION").exists(), report
        assert Path("models/owned/notes").read_text() == "keep"
        assert Path("models/test").read_text().strip() == "model"
        assert Path("udocker/repos/test/reader/v1/manifest").is_file()
        if dedicated:
            assert Path("bin/llmpod-node").stat().st_uid == 0
        else:
            assert not Path("bin").exists()
        script = Path("/fixture/install").read_text().replace("ws://127.0.0.1:1/ws/node", url)
        subprocess.run(["bash"], input=script, text=True, check=True, env=os.environ | {"LLMPOD_HOME": str(home)})
        await register("after-purge", new=True)
        assert not Path("data/decommissioned").exists()
        assert Path("udocker/lib/VERSION").stat().st_size
        assert Path("models/owned/notes").read_text() == "keep"
        await asyncio.to_thread(subprocess.run, ["llmpod-node", "stop"], check=True)
        print("Purge preserved user data and allowed fresh registration", flush=True)


async def run():
    fresh = sys.argv[1:] == ["--fresh"]
    if not fresh:
        async with asyncio.timeout(35):
            await main()
    async with asyncio.timeout(35):
        await purge(fresh=fresh)


if __name__ == "__main__":
    asyncio.run(run())
