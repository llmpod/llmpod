"""Download source for a udocker Node while the current Node remains online."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import ssl
import tarfile

import httpx

import llmpod
from llmpod.apps.node.native_launcher import Installation, VERSION
from llmpod.apps.node.upgrader import UpgradeOutcome
from llmpod.core.async_cleanup import finish_cleanup
from llmpod.services.version_service import parse_version

log = logging.getLogger(__name__)


def stage_release(install: Installation, version: str, url: str, ca: str):
    stage = install.stage
    # Only the version comes from the Manager. Never execute image_ref or use
    # a download URL supplied in an RPC message.
    base = httpx.URL(url)
    if base.scheme != "https" or not base.host or base.query or base.fragment or base.userinfo:
        raise ValueError("node_release_url must be an HTTPS directory")
    name = f"llmpod-node-{version}-src.tar.gz"
    package_url = url.rstrip("/") + "/" + name
    stage.mkdir(parents=True)
    if stage.stat().st_dev != install.src.stat().st_dev:
        raise ValueError("tmp 与 src 必须位于同一持久卷")
    archive = stage / name
    digest = hashlib.sha256()
    with httpx.Client(verify=ssl.create_default_context(cafile=ca or None), timeout=30) as client:
        with client.stream("GET", package_url + ".sha256") as response:
            response.raise_for_status()
            checksum = next(response.iter_bytes(1024), b"").split()
        if not checksum or not re.fullmatch(rb"[A-Fa-f0-9]{64}", checksum[0]):
            raise ValueError("invalid SHA-256 file")
        with client.stream("GET", package_url) as response, archive.open("wb") as dest:
            response.raise_for_status()
            for chunk in response.iter_bytes(1024 * 1024):
                if dest.tell() + len(chunk) > 64 * 1024**2:
                    raise ValueError("node archive exceeds 64 MiB")
                dest.write(chunk)
                digest.update(chunk)
    if digest.hexdigest() != checksum[0].decode().lower():
        raise ValueError("SHA-256 mismatch")
    with tarfile.open(archive, "r:gz") as package:
        size = 0
        for member in package:
            path = Path(member.name)
            size += member.size
            if (
                not path.parts
                or path.parts[0] != "src"
                or ".." in path.parts
                or not (member.isfile() or member.isdir())
                or size > 128 * 1024**2
            ):
                raise ValueError("invalid source archive")
            package.extract(member, stage, filter="data")
    archive.unlink()
    src = stage / "src"
    if (src / "VERSION").read_text().strip() != version or not (src / "llmpod/apps/node/app.py").is_file():
        raise ValueError("package version mismatch or missing node entry")
    if (src / "RUNTIME").read_text().strip() != install.runtime_id:
        raise ValueError("运行环境需要更新，请先停止推理并用添加节点脚本更新运行环境")


class NativeUpgrader:
    def __init__(self, settings, agent, report, switch, *, data_link):
        self.install = Installation(Path(os.environ["LLMPOD_HOME"]))
        self.settings = settings
        self.agent = agent
        self.report = report
        self.switch = switch
        self.data_link = data_link
        self.task = None
        self.node_id = ""

    @property
    def busy(self) -> bool:
        # The old Node can continue accepting tasks during a slow download.
        return self.data_link.paused or self.agent.maintenance or self.install.pending.exists()

    async def registered(self, node_id: str):
        result = self.install.registered(llmpod.__version__, node_id)
        self.node_id = node_id
        if result:
            detail = result.get("detail")
            await self.report(
                UpgradeOutcome(
                    "not_ready" if detail else "success", target_version=result["target_version"], detail=detail
                )
            )
            self.install.result.unlink(missing_ok=True)

    async def handle_upgrade(self, params: dict):
        if self.busy or not self.node_id or (self.task is not None and not self.task.done()):
            return
        target = str(params.get("target_version") or "")
        if not VERSION.fullmatch(target) or not self.settings.node_release_url:
            await self.report(
                UpgradeOutcome(
                    "not_supported", target_version=target, detail="需要有效的版本号和 LLMPOD_NODE_RELEASE_URL"
                )
            )
            return
        current = parse_version(llmpod.__version__)
        desired = parse_version(target)
        if current is None or desired is None or desired <= current:
            return
        # Leave the channel reader available for heartbeats and other RPCs.
        self.task = asyncio.create_task(self._prepare(target), name="native-upgrade")

    async def _resume(self):
        try:
            await self.agent.resume_after_upgrade()
        finally:
            await self.data_link.resume()

    async def _prepare(self, target: str):
        stage = self.install.stage
        phase = "pull_failed"
        try:
            log.info("Staging udocker node %s", target)
            await asyncio.to_thread(
                stage_release, self.install, target, self.settings.node_release_url, self.settings.node_release_ca
            )
            phase = "create_failed"
            # Keep inference available through download and verification. Drain
            # before closing SQLite, which can still be used for engine lookup.
            try:
                await self.data_link.suspend()
                await finish_cleanup(self.agent.suspend_for_upgrade())
                self.install.propose(target, self.node_id)
            except (Exception, asyncio.CancelledError):
                await finish_cleanup(self._resume())
                raise
        except Exception as exc:
            log.warning("Cannot prepare node %s: %s", target, exc)
            shutil.rmtree(stage, ignore_errors=True)
            await self.report(
                UpgradeOutcome(phase, target_version=target, error_class=type(exc).__name__, detail=str(exc)[:200])
            )
            return
        self.switch()
