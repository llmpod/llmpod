"""Offline check, invoked inside the test container by udocker_users.sh."""

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

import websockets

from llmpod.apps.node.deployers.udocker import UDockerDeployer
from llmpod.apps.node.native_state import runtime_arch
from llmpod.tunnel.schemas import DeploySpec
from llmpod.utils.docker_naming import LABEL_MANAGED, LABEL_NODE_ID


def local_image(repo):
    """Build a tiny image from the fixture container without a registry or Docker socket."""
    image = repo / "repos/test/reader/v1"
    image.mkdir(parents=True)
    (image / "TAG").touch()
    (image / "v2").touch()

    def blob(content):
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        path = repo / "layers" / digest
        path.write_bytes(content)
        (image / digest).symlink_to(path)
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


async def main():
    dedicated = Path("bin/.dedicated").exists()
    deployer = UDockerDeployer(repo_dir="udocker", exec_mode="P2")
    local_image(deployer.repo)
    identity = Path("data/node_id")
    old = identity.read_text().strip()
    spec = DeploySpec(
        name="reader",
        image="test/reader:v1",
        args=["/data/models/test"],
        volumes={"/data/models": "/data/models"},
        labels={LABEL_MANAGED: "true", LABEL_NODE_ID: old},
    )
    await deployer.deploy(spec)
    while (await deployer.inspect(spec.name)).Running:
        await asyncio.sleep(0.1)
    output = await deployer.logs(spec.name)
    assert "model" in output.splitlines(), output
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
            await ws.send(json.dumps({"method": "$node_decommission", "params": {"request": "test-retire"}}))
            async for frame in ws:
                message = json.loads(frame)
                if message.get("method") == "$node_decommission_ack":
                    assert message["params"] == {"request": "test-retire", "cleaned": True}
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
        assert await deployer.image_exists(spec.image)
        assert Path("models/test").read_text().strip() == "model"
        await asyncio.to_thread(subprocess.run, ["flock", "-w", "5", "data/launcher.lock", "true"], check=True)
        script = Path("/fixture/install").read_text().replace("ws://127.0.0.1:1/ws/node", url)
        script = script.replace("BOOTSTRAP_TOKEN=test-only", "BOOTSTRAP_TOKEN=new-test-token")
        subprocess.run(["bash"], input=script, text=True, check=True, env=os.environ | {"LLMPOD_HOME": os.getcwd()})
        await registered.wait()
        await wait_for(lambda: identity.exists() and identity.read_text() == "new")
        assert "LLMPOD_LOG_LEVEL=INFO" in env.read_text()
        await asyncio.to_thread(subprocess.run, ["llmpod-node", "stop"], check=True)
        print("WS decommission and fresh registration OK")


async def run():
    async with asyncio.timeout(35):
        await main()


if __name__ == "__main__":
    asyncio.run(run())
