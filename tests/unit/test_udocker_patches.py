"""Run the exact support modules installed into udocker, without external services."""

import asyncio
import hashlib
from pathlib import Path
import re
import time

import httpx
import pytest

from scripts.udocker.patches import llmpod_transfer as transfer
from scripts.udocker.patches import llmpod_cache as cache


class Body(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        yield self.data


def key(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("case", ["ranges", "ignored", "resume", "bad-range", "bad-data", "limit", "cancel"])
async def test_parallel_transfers(tmp_path, monkeypatch, case):
    monkeypatch.setattr(transfer, "CHUNK", 1024)
    monkeypatch.setenv("LLMPOD_UDOCKER_DOWNLOAD_CONCURRENCY", "3")
    blobs = {key(data): data for data in (bytes(range(256)) * 20, b"other" * 301, b"small")}
    layers = [dict(digest=d, size=len(data)) for d, data in blobs.items()]
    first = layers[0]["digest"]
    if case == "resume":
        (tmp_path / (".partial-" + first)).write_bytes(blobs[first][:1024] + b"\0" * 4096)
        (tmp_path / (".partial-" + first + ".parts")).write_text("0-1024\n")
    active = peak = 0
    seen = []

    async def send(req):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            digest = req.url.path.split("/")[-1]
            data = blobs[digest]
            rng = req.headers.get("range")
            seen.append((digest, rng))
            if case == "cancel":
                await asyncio.sleep(30)
            if case == "limit" and len(seen) == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            if case == "bad-data":
                data = b"?" * len(data)
            if not rng or case == "ignored":
                return httpx.Response(200, stream=Body(data))
            start, end = map(int, re.findall("[0-9]+", rng))
            header = f"bytes {start}-{end}/{len(data)}" if case != "bad-range" else "invalid"
            return httpx.Response(206, headers={"Content-Range": header}, stream=Body(data[start : end + 1]))
        finally:
            active -= 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        pool = transfer.Transfers(client, "")
        task = asyncio.create_task(pool.run(tmp_path, "https://example.invalid/", layers))
        if case == "cancel":
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert active == 0 and not (tmp_path / first).exists()
        elif case.startswith("bad"):
            with pytest.raises(ExceptionGroup):
                await task
            assert not (tmp_path / first).exists()
        else:
            await task
            assert 1 < peak <= 3
            assert pool.done == pool.total
            assert all((tmp_path / name).read_bytes() == value for name, value in blobs.items())
            if case == "resume":
                assert (first, "bytes=0-1023") not in seen
            if case == "limit":
                assert pool.limit == 1
            count = len(seen)
            await transfer.Transfers(client, "").run(tmp_path, "https://example.invalid/", layers)
            assert len(seen) == count


async def test_parallel_registry_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("LLMPOD_UDOCKER_DOWNLOAD_CONCURRENCY", "3")
    blobs = {key(b): b for b in (b"one", b"two", b"three", b"four")}
    challenge = 'Bearer realm="https://registry.test/token",scope="repository:test:pull"'
    requests = []
    renewals = []
    ready = asyncio.Event()

    def renew(header, retries):
        renewals.append(header)
        return "Authorization: Bearer new"

    async def send(req):
        if req.headers["authorization"] == "Bearer old":
            requests.append(req.url)
            if len(requests) == 3:
                ready.set()
            await asyncio.wait_for(ready.wait(), 2)
            return httpx.Response(401, headers={"WWW-Authenticate": challenge})
        assert req.headers["authorization"] == "Bearer new"
        return httpx.Response(200, stream=Body(blobs[req.url.path.split("/")[-1]]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        pool = transfer.Transfers(client, "Authorization: Bearer old", renew)
        await pool.run(tmp_path, "https://registry.test/", [dict(digest=k, size=len(v)) for k, v in blobs.items()])
    assert len(requests) == 3
    assert renewals == [challenge]
    assert all((tmp_path / k).read_bytes() == v for k, v in blobs.items())


async def test_redirect_cannot_refresh_registry_auth():
    async def send(req):
        if req.url.host == "registry.test":
            return httpx.Response(307, headers={"Location": "https://cdn.test/layer"})
        return httpx.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://cdn.test/token"'})

    def unexpected(*args):
        pytest.fail("redirected response triggered registry authentication")

    async with httpx.AsyncClient(transport=httpx.MockTransport(send), follow_redirects=True) as client:
        pool = transfer.Transfers(client, "Authorization: Bearer old", unexpected)
        async with pool.stream("https://registry.test/layer", {}) as response:
            assert response.status_code == 401


async def test_shared_bandwidth_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("LLMPOD_UDOCKER_DOWNLOAD_BPS", "20480")
    blobs = [b"1" * 2048, b"2" * 2048]

    async def send(req):
        return httpx.Response(200, stream=Body(next(b for b in blobs if req.url.path.endswith(key(b)))))

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        start = time.monotonic()
        await transfer.Transfers(client, "").run(
            tmp_path, "https://test/", [dict(digest=key(b), size=len(b)) for b in blobs]
        )
        assert time.monotonic() - start >= 0.19


def test_reflink_references_and_fallback(tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace

    monkeypatch.setenv("UDOCKER_DIR", str(tmp_path))
    layer = tmp_path / "layer"
    layer.write_text("pristine")
    count = 0

    def extract(layers, path):
        nonlocal count
        count += 1
        shutil.copyfile(layers[0], Path(path) / "value")
        return True

    def copy(args, **kwargs):
        assert "--reflink=always" in args
        shutil.copytree(args[-2], args[-1], dirs_exist_ok=True)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cache, "supported", lambda folder: True)
    monkeypatch.setattr(cache.subprocess, "run", copy)
    for name in ("one", "two"):
        root = tmp_path / "containers" / name / "ROOT"
        root.mkdir(parents=True)
        assert cache.unpack([layer], root, extract)
        assert (root / "value").read_text() == "pristine"
        (root / "value").write_text(name)
    assert count == 1
    digest = (root.parent / ".llmpod-base").read_text()
    for name in ("one", "two"):
        shutil.rmtree(tmp_path / "containers" / name)
        cache.release(digest)
        assert (tmp_path / "base" / digest).exists() == (name == "one")
    assert layer.exists()
    monkeypatch.setattr(cache, "supported", lambda folder: False)
    root.mkdir(parents=True)
    assert cache.unpack([layer], root, extract)
    assert count == 2 and not (tmp_path / "base" / digest).exists()


@pytest.mark.parametrize("error", ["Invalid cross-device link", "No space left on device"])
@pytest.mark.parametrize("existing", [False, True])
def test_clone_failure_only_reclaims_unreferenced_cache(tmp_path, monkeypatch, error, existing):
    from types import SimpleNamespace

    monkeypatch.setenv("UDOCKER_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "supported", lambda folder: True)
    layer = tmp_path / "layer"
    layer.write_text("layer")

    def extract(layers, path):
        assert Path(path).is_relative_to(tmp_path / "containers")
        (Path(path) / "file").write_text("file")
        return True

    if existing:
        first = tmp_path / "containers/first/ROOT"
        first.mkdir(parents=True)
        monkeypatch.setattr(cache.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
        assert cache.unpack([layer], first, extract)
    root = tmp_path / "containers/second/ROOT"
    root.mkdir(parents=True)
    monkeypatch.setattr(cache.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stderr=error))
    if error.startswith("Invalid"):
        assert cache.unpack([layer], root, extract)
        assert (root / "file").exists()
    else:
        with pytest.raises(OSError, match=error):
            cache.unpack([layer], root, extract)
    assert not (root.parent / ".llmpod-base").exists()
    assert len([p for p in (tmp_path / "base").iterdir() if p.is_dir()]) == int(existing)
    assert layer.is_file()
