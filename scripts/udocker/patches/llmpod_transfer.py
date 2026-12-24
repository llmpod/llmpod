"""udocker 1.3.17 V2 blob transfer. Only the CLI process imports this module."""

import asyncio
from contextlib import asynccontextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
from email.utils import parsedate_to_datetime
import time

import httpx

CHUNK = 32 * 1024**2


class NoRange(Exception):
    pass


class Transfers:
    def __init__(self, client, auth, refresh=None):
        self.client = client
        self.auth = auth
        self.refresh = refresh
        self.auth_lock = asyncio.Lock()
        self.limit = max(1, min(64, int(os.getenv("LLMPOD_UDOCKER_DOWNLOAD_CONCURRENCY", "8"))))
        self.bps = max(0, int(os.getenv("LLMPOD_UDOCKER_DOWNLOAD_BPS", "0")))
        self.active = 0
        self.gate = asyncio.Condition()
        self.resume_at = self.available = self.last = 0
        self.done = self.total = 0

    @asynccontextmanager
    async def slot(self):
        async with self.gate:
            await self.gate.wait_for(lambda: self.active < self.limit)
            self.active += 1
        try:
            while self.resume_at > time.monotonic():
                await asyncio.sleep(self.resume_at - time.monotonic())
            yield
        finally:
            async with self.gate:
                self.active -= 1
                self.gate.notify_all()

    def progress(self, change):
        self.done += change
        now = time.monotonic()
        if now - self.last > 0.3 or self.done == self.total:
            print("LLMPOD_PROGRESS download", self.done, self.total, flush=True)
            self.last = now

    async def part(self, url, fd, start, end, size, ranged):
        pos = start
        for attempt in range(4):
            if pos == end:
                return
            headers = {"Accept-Encoding": "identity"}
            if ranged:
                headers["Range"] = f"bytes={pos}-{end - 1}"
            try:
                async with self.slot(), self.stream(url, headers) as resp:
                    if resp.status_code == 429:
                        self.limit = max(1, self.limit // 2)
                        delay = resp.headers.get("retry-after", "")
                        if delay and not delay.isdigit():
                            try:
                                delay = str(max(0, int(parsedate_to_datetime(delay).timestamp() - time.time() + 1)))
                            except (ValueError, TypeError, OverflowError):
                                delay = ""
                        self.resume_at = max(
                            self.resume_at, time.monotonic() + (int(delay) if delay.isdigit() else 2**attempt)
                        )
                    if ranged and resp.status_code in (200, 416):
                        raise NoRange
                    resp.raise_for_status()
                    if ranged and (
                        resp.status_code != 206 or resp.headers.get("content-range") != f"bytes {pos}-{end - 1}/{size}"
                    ):
                        raise ValueError("invalid Content-Range")
                    async for block in resp.aiter_raw(256 * 1024):
                        if pos + len(block) > end:
                            raise ValueError("oversize blob")
                        if self.bps:
                            now = time.monotonic()
                            self.available = max(self.available, now) + len(block) / self.bps
                            await asyncio.sleep(self.available - now)
                        if os.pwrite(fd, block, pos) != len(block):
                            raise OSError("short write")
                        pos += len(block)
                        self.progress(len(block))
                    if pos != end:
                        raise httpx.ReadError("incomplete blob")
                    return
            except httpx.HTTPError as exc:
                if attempt == 3:
                    error = (
                        f"HTTP {exc.response.status_code}"
                        if isinstance(exc, httpx.HTTPStatusError)
                        else type(exc).__name__
                    )
                    raise ValueError(f"blob download failed ({error})") from None
                if not ranged:
                    self.progress(start - pos)
                    pos = start
                await asyncio.sleep(2**attempt)

    @asynccontextmanager
    async def stream(self, url, headers):
        # A pull can outlive a registry's short-lived bearer token. Only
        # accept a challenge from the original registry, never a redirected CDN.
        auth = self.auth
        if auth:
            headers["Authorization"] = auth.partition(":")[2].strip()
        async with self.client.stream("GET", url, headers=headers) as resp:
            challenge = resp.headers.get("www-authenticate", "")
            if not (
                resp.status_code == 401
                and self.refresh
                and not resp.history
                and challenge.startswith("Bearer ")
                and 'error="insufficient_scope"' not in challenge
            ):
                yield resp
                return
        async with self.auth_lock:
            if self.auth == auth:
                renewed = await asyncio.to_thread(self.refresh, challenge, 2)
                if not renewed:
                    raise httpx.RequestError("registry authentication failed")
                self.auth = renewed
                print("Info: refreshed registry authorization (HTTP 401)", flush=True)
        headers["Authorization"] = self.auth.partition(":")[2].strip()
        async with self.client.stream("GET", url, headers=headers) as resp:
            yield resp

    async def layer(self, directory, prefix, digest, size):
        path = directory / digest
        url = prefix + digest

        def verified(file):
            if file.is_symlink() or not file.is_file() or file.stat().st_size != size:
                return False
            with file.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest() == digest[7:]

        if await asyncio.to_thread(verified, path):
            self.progress(size)
            return
        partial = directory / (".partial-" + digest)
        markers = partial.with_suffix(".parts")
        partial.touch(exist_ok=True)
        with partial.open("r+b") as stream:
            fd = stream.fileno()
            if os.fstat(fd).st_size != size:
                markers.unlink(missing_ok=True)
                stream.truncate(size)
            complete = set(markers.read_text().splitlines()) if markers.exists() else set()

            async def fetch(start):
                end = min(size, start + CHUNK)
                key = f"{start}-{end}"
                if key in complete:
                    self.progress(end - start)
                    return
                await self.part(url, fd, start, end, size, size > CHUNK)
                with markers.open("a") as file:
                    file.write(key + "\n")

            if size > CHUNK:
                # Probe one byte before scheduling segments for this layer.
                try:
                    await self.part(url, fd, 0, 1, size, True)
                    self.progress(-1)
                except NoRange:
                    markers.unlink(missing_ok=True)
                    await self.part(url, fd, 0, size, size, False)
                else:
                    async with asyncio.TaskGroup() as group:
                        for start in range(0, size, CHUNK):
                            group.create_task(fetch(start))
            else:
                await fetch(0)
        markers.unlink(missing_ok=True)
        if self.done == self.total:
            print("LLMPOD_PROGRESS verify", self.done, self.total, flush=True)
        if not await asyncio.to_thread(verified, partial):
            partial.unlink()
            raise ValueError("SHA256 mismatch " + digest)
        partial.replace(path)

    async def run(self, directory, prefix, layers):
        sizes = {}
        for layer in layers:
            digest, size = layer["digest"], layer["size"]
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest) or not isinstance(size, int) or not 0 <= size <= 2**40:
                raise ValueError("invalid blob descriptor")
            sizes[digest] = size
        self.total = sum(sizes.values())
        async with asyncio.TaskGroup() as group:
            for digest, size in sizes.items():
                group.create_task(self.layer(directory, prefix, digest, size))


async def transfer(api, repo, layers):
    directory = Path(api.localrepo.layersdir)
    prefix = api.registry_url.rstrip("/") + "/v2/" + repo + "/blobs/"
    async with httpx.AsyncClient(follow_redirects=True, timeout=60) as client:
        await Transfers(client, api.v2_auth_header, api._get_v2_auth).run(directory, prefix, layers)
    files = []
    for layer in reversed(layers):
        digest = layer["digest"]
        if not api.localrepo.add_image_layer(str(directory / digest)):
            raise ValueError("cannot link image layer")
        files.append(digest)
    return files


def pull(api, repo, layers):
    with (Path(api.localrepo.layersdir) / ".llmpod-download.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return asyncio.run(transfer(api, repo, layers))
        except Exception as exc:
            while isinstance(exc, ExceptionGroup):
                exc = exc.exceptions[0]
            print("Error: image download", str(exc), flush=True)
            return []


def registries(api):
    from urllib.parse import urlsplit

    original = api.registry_url
    if not api.v2_auth_token and urlsplit(original).hostname in (
        "registry-1.docker.io",
        "registry.hub.docker.com",
        "docker.io",
    ):
        for item in os.getenv("LLMPOD_UDOCKER_REGISTRY_MIRRORS", "").split(","):
            url = urlsplit(item.strip())
            if url.scheme == "https" and url.hostname and not (url.username or url.query or url.fragment):
                yield item.strip().rstrip("/")
    yield original
