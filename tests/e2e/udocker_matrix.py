"""Hermetic HTTPS release server and Manager control channel for the package matrix."""

import asyncio
from functools import partial
import http.server
import hashlib
import shutil
import tarfile
import json
import os
from pathlib import Path
import ssl
import subprocess
import threading

import websockets


def verify_tools():
    # Ubuntu 自带的 glibc 库也能复现昇腾平台的预加载冲突。
    libm = Path(f"/lib/{os.uname().machine}-linux-gnu/libm.so.6")
    system = Path("/usr/local/bin")
    assert libm.is_file() and system.is_mount()
    env = {**os.environ, "LD_PRELOAD": str(libm)}

    def run(name, *args):
        return subprocess.check_output([f"runtime/tools/bin/{name}", *args], env=env, timeout=5)

    def check_bundled():
        assert b"musl" in run("curl", "--version")
        assert b"ELF" in run("file", "runtime/python/bin/python3.12")

    check_bundled()
    # 在容器专用的 tmpfs 中模拟已安装但缺少 HTTPS 或 magic 数据库的系统工具。
    curl, file = system / "curl", system / "file"
    curl.write_text("#!/bin/sh\necho 'Protocols: http'\n")
    file.write_text("#!/bin/sh\necho 'data'\n")
    curl.chmod(0o755)
    file.chmod(0o755)
    check_bundled()
    curl.write_text('#!/bin/sh\nif [ "$1" = -q ]; then echo "Protocols: http https"; else echo "curl $*"; fi\n')
    file.write_text('#!/bin/sh\nif [ "$1" = -Lb ]; then echo ELF; else echo "file $*"; fi\n')
    assert run("curl", "--version") == b"curl --version\n"
    assert run("file", "model") == b"file model\n"
    curl.unlink()
    file.unlink()
    print("System curl/file selection and bundled fallback OK", flush=True)


def upgrade_fixtures():
    """Build test-only candidates without changing the distribution under test."""
    root = Path("/tmp/releases")
    root.mkdir()
    for item in Path("/dist").glob("llmpod-*.gz*"):
        (root / item.name).symlink_to(item)
    version = os.environ["INITIAL_VERSION"]
    with tarfile.open(root / f"llmpod-node-{version}-src.tar.gz") as source:
        source.extractall("/tmp/candidate", filter="data")
    src = Path("/tmp/candidate/src")
    arch = os.environ["NODE_ARCH"]
    marker = src / ("RUNTIME.arm64" if arch == "arm64" else "RUNTIME")
    initial = marker.read_text().strip()
    # Vary gzip's timestamp to force a real runtime exchange with identical payload.
    tmp = root / "runtime.tmp"
    shutil.copyfile(root / f"llmpod-runtime-{initial}-linux-{arch}.tar.gz", tmp)
    with tmp.open("r+b") as stream:
        stream.seek(4)
        stream.write(bytes([1, 0, 0, 0]))
    with tmp.open("rb") as stream:
        other = hashlib.file_digest(stream, "sha256").hexdigest()
    tmp.rename(root / f"llmpod-runtime-{other}-linux-{arch}.tar.gz")
    for target, digest in (("9997.1.1-test", initial), ("9998.1.1", other), ("9999.1.1", initial)):
        (src / "VERSION").write_text(target + "\n")
        marker.write_text(digest + "\n")
        (src / "llmpod/__init__.py").write_text(f'__version__="{target}"\n')
        if target == "9999.1.1":
            (src / "llmpod/apps/node/app.py").write_text('raise RuntimeError("simulated startup failure")')
        archive = root / f"llmpod-node-{target}-src.tar.gz"
        with tarfile.open(archive, "w:gz") as package:
            package.add(src, arcname="src")
        Path(str(archive) + ".sha256").write_text(
            hashlib.sha256(archive.read_bytes()).hexdigest() + "  " + archive.name + "\n"
        )
    return str(root)


async def verify_upgrade(ws, connected):
    async def notification(ws, name, **params):
        await ws.send(json.dumps(dict(method=name, params=params)))

    async def result(ws):
        async with asyncio.timeout(90):
            async for frame in ws:
                msg = json.loads(frame)
                if msg.get("method") == "$node_upgrade_result":
                    print("upgrade", msg["params"], flush=True)
                    return msg["params"]
        raise AssertionError("missing upgrade result")

    old = Path("runtime/ID").read_text()

    async def propose(ws, target, auto=False):
        await notification(ws, "$node_upgrade", target_version=target, auto=auto)

    await propose(ws, "9997.1.1-test")
    ws, _ = await asyncio.wait_for(connected.get(), 60)
    assert (await result(ws))["result"] == "success"
    assert Path("runtime/ID").read_text() == old
    simulate = subprocess.Popen(["proot", "60"], executable="/bin/sleep")
    try:
        await propose(ws, "9998.1.1")
        assert "发现手动启动" in (await result(ws))["detail"]
    finally:
        simulate.terminate()
        simulate.wait()
    await propose(ws, "9998.1.1", True)
    confirmations = 0
    async with asyncio.timeout(75):
        async for msg in ws:
            data = json.loads(msg)
            if data.get("method") == "$node_upgrade_confirm":
                await notification(ws, "$node_upgrade_confirm", request=data["params"]["request"], allowed=True)
                confirmations += 1
                if confirmations == 2:
                    break
            if data.get("method") == "$node_upgrade_result":
                raise AssertionError(data)
    ws, _ = await asyncio.wait_for(connected.get(), 50)
    assert (await result(ws))["result"] == "success"
    assert Path("runtime/ID").read_text() != old
    new = Path("runtime/ID").read_text()
    await propose(ws, "9999.1.1")
    ws, info = await asyncio.wait_for(connected.get(), 90)
    assert info["rollback_versions"] == ["9999.1.1"]
    assert "已回滚" in (await result(ws))["detail"]
    async with asyncio.timeout(30):
        while True:
            message = json.loads(await ws.recv())
            if message.get("method") == "$heartbeat":
                assert message["params"]["info"]["rollback_versions"] == ["9999.1.1"]
                break
    assert Path("runtime/ID").read_text() == new and Path("src/VERSION").read_text().strip() == "9998.1.1"
    assert Path("data/node_id").read_text() == "fixture-1"
    assert not Path("tmp/upgrade").exists()
    assert Path("/tmp/weights/test").read_text() == "model"
    print("source-only, busy refusal, auto runtime switch and failure rollback OK", flush=True)


async def main():
    os.chdir("/tmp")
    os.environ.update(
        PATH="/fixture/runtime/tools/bin:" + os.environ["PATH"],
        LLMPOD_HOME="/tmp/node",
        LLMPOD_MODEL_STORE_DIR="/tmp/weights",
        LLMPOD_UDOCKER_REPO_DIR="/tmp/images",
    )
    Path("/tmp/user").mkdir()
    upgrades = os.environ["UBUNTU_VERSION"] == "24.04"
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 18443),
        partial(http.server.SimpleHTTPRequestHandler, directory=upgrade_fixtures() if upgrades else "/dist"),
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain("/fixture/cert.pem", "/fixture/key.pem")
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    connected = asyncio.Queue()

    async def manager(ws):
        hello = json.loads(await ws.recv())
        assert hello["method"] == "$hello"
        await ws.send(json.dumps({"method": "$register_ack", "params": {"node_id": "fixture-1"}}))
        await connected.put((ws, hello["params"]["info"]))
        await ws.wait_closed()

    async with websockets.serve(manager, "127.0.0.1", 18765):
        subprocess.run(["bash", "/fixture/install"], check=True)
        os.chdir("/tmp/node")
        try:
            ws, _ = await asyncio.wait_for(connected.get(), 40)
            assert "LLMPOD_NODE_RELEASE_CA=/fixture/cert.pem" in Path(".env").read_text().splitlines()
            if upgrades:
                del os.environ["LLMPOD_NODE_RELEASE_CA"]
                await asyncio.to_thread(subprocess.run, ["bin/llmpod-node", "restart"], check=True)
                ws, _ = await asyncio.wait_for(connected.get(), 40)
            assert Path("data/proot.json").is_file()
            verify_tools()
            subprocess.run(["bin/llmpod-node", "doctor"], check=True)
            os.environ.update(
                UDOCKER_DIR="/tmp/images",
                LLMPOD_DEPLOYER_TYPE="udocker",
                PATH="/tmp/node/runtime/tools/bin:" + os.environ["PATH"],
            )
            Path("/tmp/weights/test").write_text("model")
            code = """
import sys,asyncio
sys.path.insert(0,"/fixture")
from udocker_decommission import local_image, UDockerDeployer, DeploySpec
import json
mode=json.load(open("data/proot.json"))["mode"]
async def main():
    d=UDockerDeployer(repo_dir="/tmp/images",exec_mode=mode)
    local_image(d.repo)
    spec=DeploySpec(name="reader",image="test/reader:v1",args=["/data/models/test"],volumes={"/data/models":"/data/models"})
    await d.deploy(spec)
    while (await d.inspect("reader")).Running:
        await asyncio.sleep(.1)
    output=await d.logs("reader")
    assert "model" in output.splitlines(), output
    await d.remove("reader")
    assert await d.image_exists(spec.image)
asyncio.run(main())
"""
            subprocess.run(["runtime/python/bin/python3", "-IB", "-c", code], check=True, timeout=60)
            assert Path("data/node_id").read_text() == "fixture-1"
            assert not ws.close_code
            print("HTTPS, registration, file, udocker and custom model mount OK", flush=True)
            if upgrades:
                subprocess.run(["runtime/python/bin/python3", "-IB", "/fixture/udocker_whiteouts.py"], check=True)
                await verify_upgrade(ws, connected)
        finally:
            if __import__("sys").exc_info()[0] and Path("logs/node.log").exists():
                print(Path("logs/node.log").read_text()[-2000:])
            subprocess.run(["bin/llmpod-node", "stop"], check=True)
            server.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
