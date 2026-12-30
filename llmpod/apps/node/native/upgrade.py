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
import subprocess
import tarfile
import uuid

import httpx

import llmpod
from llmpod.apps.node.agent import resume_node_after_upgrade
from llmpod.apps.node.native.cli import ENTRY_PROGRAMS
from llmpod.apps.node.native.launcher import Installation, VERSION
from llmpod.apps.node.native.state import required_runtime, runtime_arch
from llmpod.apps.node.native.environment import download_env
from llmpod.apps.node.upgrader import UpgradeOutcome
from llmpod.utils.async_cleanup import finish_cleanup
from llmpod.services.version_service import parse_version

log = logging.getLogger(__name__)
OFFICIAL_RELEASE_URL = "https://llmpod.ai/src/download/node"
_PROC = Path("/proc")


def check_idle(home: Path):
    from llmpod.apps.node.deployers.udocker import has_running_workloads

    repo = Path(os.environ.get("UDOCKER_DIR", home / "udocker"))
    busy = "运行环境更新需先停止推理，再点击升级。自动升级将在空闲后重试。"
    if has_running_workloads(repo):
        raise RuntimeError(busy)
    containers = os.fsencode(repo / "containers") + b"/"
    for proc in _PROC.iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
            if any(containers in arg for arg in args):
                raise RuntimeError(busy)
            # 共享安装可能被其他账号手动启动。命令行未暴露仓库路径时也不能认定空闲。
            runner = args[0].rsplit(b"/", 1)[-1]
            if runner.startswith((b"proot", b"fakechroot")) or (
                b"run" in args and any(b"udocker" in arg for arg in args)
            ):
                raise RuntimeError(f"发现手动启动的推理环境（PID {proc.name}），请确认停止后重试。")
            # 普通用户通常无权读取其他账号的 environ，不要求无关系统进程提供该权限。
            if proc.stat().st_uid == os.geteuid() and b"FAKECHROOT_BASE=" in (proc / "environ").read_bytes():
                raise RuntimeError(busy)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            # 已退出、尚未被父进程回收的进程没有运行中的实例，但其 environ 可能拒绝访问。
            try:
                fields = (proc / "stat").read_bytes().rpartition(b") ")[2]
                state = fields.partition(b" ")[0]
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError:
                state = b""
            if state in (b"Z", b"X"):
                continue
            raise RuntimeError(f"无法确认手动推理进程状态，请检查 {proc} 的访问权限。") from exc


def _download_official(helper: str, archive: Path, expected: str, ca: str):
    env = download_env()
    env["LLMPOD_NODE_RELEASE_CA"] = ca or ""
    subprocess.run(
        ["bash", Path(__file__).with_name(helper), archive.name, expected, archive],
        env=env,
        check=True,
    )
    with archive.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256")


def stage_runtime(install, digest, base, ca):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("无效的运行环境 ID")
    check_idle(install.home)
    name = f"llmpod-runtime-{digest}-linux-{runtime_arch()}.tar.gz"
    stage = install.stage
    archive = stage / name
    if base.rstrip("/") == OFFICIAL_RELEASE_URL:
        sha = _download_official("runtime_download.sh", archive, digest, ca)
    else:
        sha = hashlib.sha256()
        with httpx.Client(verify=ssl.create_default_context(cafile=ca or None), timeout=60) as client:
            with client.stream("GET", base.rstrip("/") + "/" + name) as response, archive.open("wb") as dest:
                response.raise_for_status()
                for chunk in response.iter_bytes(1024**2):
                    if dest.tell() + len(chunk) > 1024**3:
                        raise ValueError("运行环境包过大")
                    dest.write(chunk)
                    sha.update(chunk)
    if sha.hexdigest() != digest:
        raise ValueError("运行环境包校验失败")
    with tarfile.open(archive, "r:gz") as package:
        size = 0
        for member in package:
            size += member.size
            path = Path(member.name)
            if size > 4 * 1024**3 or not path.parts or path.parts[0] not in {"bin", "runtime"} or ".." in path.parts:
                raise ValueError("运行环境包内容无效")
            package.extract(member, stage, filter="data")
    archive.unlink()
    runtime = stage / "runtime"
    (runtime / "ID").write_text(digest + "\n")
    entry = stage / "bin"
    programs = [entry / name for name in sorted(ENTRY_PROGRAMS)]
    for file in (*programs, runtime / "BUILD", runtime / "tools/bin/udocker"):
        if not file.is_file():
            raise ValueError(f"运行环境不完整 {file.name}")
    if (install.home / "bin/.dedicated").is_file():
        entry.rename(runtime / "bin")
    subprocess.run(
        [runtime / "python/bin/python3", "-I", "-B", "-c", "import udocker, llmpod.apps.node.native.upgrade"],
        check=True,
        timeout=30,
    )


def stage_release(install: Installation, version: str, url: str, ca: str):
    stage = install.stage
    # Only the version comes from the Manager. Never execute image_ref or use
    # a download URL supplied in an RPC message.
    base = httpx.URL(url)
    if base.scheme != "https" or not base.host or base.query or base.fragment or base.userinfo:
        raise ValueError("node_release_url 必须是 HTTPS 目录")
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
            raise ValueError("SHA-256 校验文件无效")
        expected = checksum[0].decode().lower()
        if url.rstrip("/") == OFFICIAL_RELEASE_URL:
            digest = _download_official("source_download.sh", archive, expected, ca)
        else:
            with client.stream("GET", package_url) as response, archive.open("wb") as dest:
                response.raise_for_status()
                for chunk in response.iter_bytes(1024 * 1024):
                    if dest.tell() + len(chunk) > 64 * 1024**2:
                        raise ValueError("节点源码包超过 64 MiB")
                    dest.write(chunk)
                    digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("源码包校验失败")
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
                raise ValueError("源码包内容无效")
            package.extract(member, stage, filter="data")
    archive.unlink()
    src = stage / "src"
    if (src / "VERSION").read_text().strip() != version or not (src / "llmpod/apps/node/app.py").is_file():
        raise ValueError("源码包版本不匹配或缺少 Node 入口")
    runtime_id = required_runtime(src)
    if runtime_id != install.runtime_id:
        stage_runtime(install, runtime_id, url, ca)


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
        self.ask_manager = None
        self.confirmation = None
        self.request_id = ""

    async def confirm(self, params):
        future = self.confirmation
        if future and not future.done() and params.get("request") == self.request_id:
            future.set_result(params.get("allowed") is True)

    async def recheck(self, target):
        self.request_id = uuid.uuid4().hex
        self.confirmation = asyncio.get_running_loop().create_future()
        await self.ask_manager({"target_version": target, "request": self.request_id})
        if not await asyncio.wait_for(self.confirmation, 10):
            raise RuntimeError("Manager 已取消自动升级或目标版本已变化")

    @property
    def busy(self) -> bool:
        # The old Node can continue accepting tasks during a slow download.
        return self.data_link.paused or self.agent.maintenance or self.install.pending.exists()

    async def registered(self, node_id: str):
        # 先在主线程提交切换、解除注册超时，再异步清理旧运行环境。
        pending = self.install.pending.exists()
        result = self.install.registered(llmpod.__version__, node_id, cleanup=False)
        if pending:
            await finish_cleanup(asyncio.to_thread(self.install.cleanup))
        self.node_id = node_id
        if result:
            detail = result.get("detail")
            if detail and result.get("rolled_back"):
                detail = f"已回滚至 {result['previous']}，{detail}。此版本须手动重试。"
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
        if params.get("auto") and self.install.blocked(self.node_id, target):
            log.info("跳过已回滚版本 %s 的自动升级", target)
            return
        current = parse_version(llmpod.__version__)
        desired = parse_version(target)
        if current is None or desired is None or desired <= current:
            return
        # Leave the channel reader available for heartbeats and other RPCs.
        self.task = asyncio.create_task(self._prepare(target, bool(params.get("auto"))), name="native-upgrade")

    async def _check_cutover(self, target: str, auto: bool, runtime: bool):
        if auto:
            await self.recheck(target)
            if self.agent.has_inflight_tasks:
                raise RuntimeError("节点任务仍在执行，自动升级将在空闲后重试。")
        if runtime:
            await asyncio.to_thread(check_idle, self.install.home)

    async def _prepare(self, target: str, auto=False):
        stage = self.install.stage
        phase = "pull_failed"
        try:
            log.info("Staging udocker node %s", target)
            await asyncio.to_thread(
                stage_release, self.install, target, self.settings.node_release_url, self.settings.node_release_ca
            )
            phase = "create_failed"
            runtime = (stage / "runtime").is_dir()
            # The download and the tunnel drain can each take minutes. Recheck
            # before draining and again before cancelling tasks/closing SQLite.
            await self._check_cutover(target, auto, runtime)
            try:
                await self.data_link.suspend()
                await self._check_cutover(target, auto, runtime)
                await finish_cleanup(self.agent.suspend_for_upgrade())
                if runtime:
                    await asyncio.to_thread(check_idle, self.install.home)
                await finish_cleanup(asyncio.to_thread(self.install.propose, target, self.node_id))
            except (Exception, asyncio.CancelledError):
                await finish_cleanup(resume_node_after_upgrade(self.agent, self.data_link))
                raise
        except Exception as exc:
            log.warning("Cannot prepare node %s: %s", target, exc)
            await finish_cleanup(asyncio.to_thread(shutil.rmtree, stage, ignore_errors=True))
            await self.report(
                UpgradeOutcome(phase, target_version=target, error_class=type(exc).__name__, detail=str(exc)[:200])
            )
            return
        self.switch()
