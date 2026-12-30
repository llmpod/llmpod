"""udocker deployment on a Linux node with a dedicated local repository."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import fcntl
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, Field, ValidationError

from llmpod.apps.node.collectors.gpu.ascend import udocker_ascend_env
from llmpod.apps.node.deployers.ascend import assigned_uuids
from llmpod.apps.node.deployers.base import Deployer
from llmpod.apps.node.exceptions import ContainerGone, TaskCancelled, TaskExecutionError
from llmpod.apps.node.ops.model_dir import model_host_path
from llmpod.apps.node.native.environment import download_env
from llmpod.config.ascend import ASCEND_DRIVER, ASCEND_DRIVER_MOUNTS, ASCEND_TOOLS, ascend_devices
from llmpod.config.constants import InstanceStage, PullImageStage
from llmpod.config.settings import settings
from llmpod.utils.async_cleanup import finish_cleanup
from llmpod.core.exceptions import ConfigError
from llmpod.tunnel.schemas import ContainerState, ContainerSummary, DeployResult, DeploySpec, RemoveResult, StopResult

log = logging.getLogger(__name__)

_ProgressCallback = Callable[[str, int, int], Awaitable[None]]
_progress: ContextVar[_ProgressCallback | None] = ContextVar("udocker_progress", default=None)
_EXEC_MODES = frozenset({"F1", "F2", "F3", "F4", "P1", "P2"})
_PROOT_MODES = frozenset({"P1", "P2"})


async def _notify(stage, done=0, total=0):
    callback = _progress.get()
    if callback is not None:
        await callback(stage, done, total)


_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,199}")
_IMAGE = re.compile(
    r"[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*"
    r"(?::[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127})?"
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_INSTANCE_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class _Workload(BaseModel):
    labels: dict[str, str] = Field(default_factory=dict)
    instances: dict[str, str | None] = Field(default_factory=dict)
    active: str | None = None
    spec_hash: str | None = None


class _Run(BaseModel):
    pid: int
    boot: str
    start: int
    exit_code: int | None = None


class _DownloadedImage(BaseModel):
    node_id: str
    image: str
    fingerprint: str


def _write_json(path: Path, model: BaseModel) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as stream:
        stream.write(model.model_dump_json())
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


_Record = TypeVar("_Record", _Workload, _Run)


def _read_record(path: Path, model: type[_Record]) -> _Record | None:
    try:
        return model.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValidationError) as exc:
        raise TaskExecutionError(f"无法读取 udocker 状态记录 {path.name}") from exc


@asynccontextmanager
async def _locked(
    path: Path, cancel_event: asyncio.Event | None = None, *, shared: bool = False, wait: bool = True
) -> AsyncIterator[int]:
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    if not wait and path.resolve() != path:
        raise ValueError("清理锁路径含软链接")
    with path.open("a+b") as lock:
        while True:
            _cancelled(cancel_event)
            try:
                fcntl.flock(lock, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not wait:
                    raise
                await asyncio.sleep(0.05)
        yield lock.fileno()
        # 关闭 fd 释放锁。启动器在登记其 PID 前保有同一 fd，可覆盖 Node 中途退出。


def _proc_identity(pid: int) -> tuple[str, int, int, int] | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    return fields[0], int(fields[2]), int(fields[3]), int(fields[19])


def _boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _service_running(run: _Run) -> bool:
    """Only the supervisor waiting for the engine can attest to service liveness."""
    if run.exit_code is not None or run.boot != _boot_id():
        return False
    leader = _proc_identity(run.pid)
    return leader is not None and leader[0] not in ("Z", "X") and leader[1:] == (run.pid, run.pid, run.start)


def _workload_groups(run: _Run) -> set[int]:
    """独立会话中的全部进程组。MindIE 会用 setpgid 把后端移出启动器的进程组。"""
    if run.boot != _boot_id():
        return set()
    leader = _proc_identity(run.pid)
    if leader is not None and leader[1:] != (run.pid, run.pid, run.start):
        return set()
    groups = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        process = _proc_identity(int(entry.name))
        if process is not None:
            state, group, session, start = process
            if session == run.pid and start >= run.start and state not in ("Z", "X"):
                if int(entry.name) != run.pid or run.exit_code is None:
                    groups.add(group)
    return groups


def _running(run: _Run) -> bool:
    return _service_running(run) or bool(_workload_groups(run))


def has_running_workloads(repo: Path) -> bool:
    """检查托管实例，包括启动器已退出但进程组还在的实例。记录异常时终止检查。"""
    try:
        directories = list((repo / ".llmpod/workloads").iterdir())
    except FileNotFoundError:
        return False
    for directory in directories:
        run = _read_record(directory / "run.json", _Run)
        if run is not None and _running(run):
            return True
    return False


def _signal_workload(run: _Run, sig: signal.Signals) -> None:
    for group in _workload_groups(run):
        with suppress(ProcessLookupError):
            os.killpg(group, sig)


def _supervise(lock_fd: int, run_path: str, *argv: str) -> None:
    """登记进程组并保存退出码，Node 进程重启后仍可查询。"""
    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    pid = os.getpid()
    identity = _proc_identity(pid)
    if identity is None:
        raise RuntimeError("cannot identify udocker supervisor")
    _, _, _, start = identity
    path = Path(run_path)
    state = _Run(pid=pid, boot=_boot_id(), start=start)
    _write_json(path, state)
    os.close(lock_fd)
    if stopping:
        state.exit_code = 143
    else:
        try:
            process = subprocess.Popen(argv)
        except OSError as exc:
            print(f"udocker run 启动失败: {exc}", file=sys.stderr)
            state.exit_code = 1
        else:
            if stopping:
                with suppress(ProcessLookupError):
                    process.terminate()
            code = process.wait()
            state.exit_code = code if code >= 0 else 128 - code
    _write_json(path, state)


def _cancelled(event: asyncio.Event | None) -> None:
    if event is not None and event.is_set():
        raise TaskCancelled("udocker 操作已取消")


def _tail_start(stream, lines: int) -> None:
    position = stream.seek(0, os.SEEK_END)
    if lines <= 0 or position == 0:
        return
    stream.seek(position - 1)
    remaining = lines + int(stream.read(1) == b"\n")
    while position:
        count = min(position, 4096)
        position -= count
        stream.seek(position)
        block = stream.read(count)
        if block.count(b"\n") >= remaining:
            stream.seek(position + len(block.rsplit(b"\n", remaining)[0]) + 1)
            return
        remaining -= block.count(b"\n")
    stream.seek(0)


class UDockerDeployer(Deployer):
    """Use udocker CLI workers and persistent, per-workload instance records."""

    reports_preparation = True

    def __init__(self, *, repo_dir: str | Path, executable: str = "udocker", exec_mode: str = "F3") -> None:
        self._repo_path = Path(repo_dir).expanduser().absolute()
        self.repo = self._repo_path.resolve()
        self.executable = executable
        self.exec_mode = exec_mode.upper()
        if self.exec_mode not in _EXEC_MODES:
            raise ConfigError("LLMPOD_UDOCKER_EXEC_MODE 仅支持 F1/F2/F3/F4/P1/P2")
        self.state_dir = self.repo / ".llmpod"
        self.runtime_dir = self.state_dir / "workloads"
        self.runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state_dir.chmod(0o700)
        self.tmp_dir = self.state_dir / "tmp"
        self.tmp_dir.mkdir(mode=0o700, exist_ok=True)
        self.image_locks_dir = self.state_dir / "image-locks"
        self.image_locks_dir.mkdir(mode=0o700, exist_ok=True)
        self._verified_blobs: dict[Path, tuple[int, ...]] = {}
        self._verified_lock = threading.Lock()

    def _env(self, *, pull: bool = False) -> dict[str, str]:
        env = download_env() if pull else os.environ.copy()
        return env | {
            "UDOCKER_DIR": str(self.repo),
            "UDOCKER_REPOS": str(self.repo / "repos"),
            "UDOCKER_LAYERS": str(self.repo / "layers"),
            "UDOCKER_CONTAINERS": str(self.repo / "containers"),
            "UDOCKER_TMP": str(self.tmp_dir),
            "UDOCKER_LOGLEVEL": "3",
        }

    def _workdir(self, name: str) -> Path:
        if not _NAME.fullmatch(name):
            raise TaskExecutionError("无效的 udocker workload 名称")
        return self.runtime_dir / name

    async def _cli(self, *args: str, cancel_event: asyncio.Event | None = None, containers: Path | None = None) -> str:
        _cancelled(cancel_event)
        env = self._env(pull=args[0] == "pull")
        if containers is not None:
            env["UDOCKER_CONTAINERS"] = str(containers)
        try:
            proc = await asyncio.create_subprocess_exec(
                self.executable,
                *args,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            raise TaskExecutionError(f"无法执行 udocker {args[0]}: {exc}") from exc

        async def terminate() -> None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(asyncio.shield(output), 5)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await output

        async def read_output():
            data = bytearray()
            async for raw in proc.stdout:
                match = re.fullmatch(rb"LLMPOD_PROGRESS (download|verify|unpack) (\d+) (\d+)\s*", raw)
                if match:
                    await _notify(match[1].decode(), int(match[2]), int(match[3]))
                else:
                    data.extend(raw)
                    if len(data) > 65536:
                        del data[:-65536]
            await proc.wait()
            return data

        output = asyncio.create_task(read_output())
        try:
            while not output.done():
                await asyncio.wait({output}, timeout=0.1 if cancel_event is not None else None)
                if cancel_event is not None and cancel_event.is_set():
                    await terminate()
                    _cancelled(cancel_event)
        except asyncio.CancelledError:
            await terminate()
            raise
        try:
            data = output.result().decode(errors="replace")
        except Exception:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
            raise
        errors = [line for line in data.splitlines() if line.startswith("Error:")]
        if args[0] == "setup":
            # CUDA 推理不依赖 NVIDIA 的 Vulkan/OpenCL ICD，udocker 仍会尝试创建目录。
            errors = [
                line
                for line in errors
                if not (
                    line.startswith("Error: creating nvidia dir ")
                    and line.endswith(("/etc/vulkan/icd.d", "/etc/OpenCL/vendors"))
                )
            ]
        reported_failure = args[0] in {"create", "setup"} and bool(errors)
        if proc.returncode or reported_failure:
            detail = re.sub(r"https?://[^\s'\"]+", "[URL]", data[-4000:])
            raise TaskExecutionError(f"udocker {args[0]} 失败（退出码 {proc.returncode}）\n{detail}")
        return data

    @staticmethod
    def _image_parts(image: str) -> tuple[str, str]:
        if not _IMAGE.fullmatch(image):
            raise TaskExecutionError("udocker 镜像须为仓库名或仓库:tag，不支持 digest 引用和自定义仓库端口")
        repo, _, tag = image.partition(":")
        return repo, tag or "latest"

    def _read_image(self, image: str) -> tuple[str, dict] | None:
        repo, tag = self._image_parts(image)
        image_dir = self.repo / "repos" / repo / tag
        try:
            if not (image_dir / "TAG").is_file():
                return None
            if (image_dir / "v2").is_file():
                manifest = json.loads((image_dir / "manifest").read_bytes())
                config = manifest["config"]
                descriptors = [config, *manifest["layers"]]
                blobs = [(blob["digest"], blob["size"], blob["digest"]) for blob in descriptors]
                config_file = image_dir / config["digest"]
            elif (image_dir / "v1").is_file():
                ancestry = json.loads((image_dir / "ancestry").read_bytes())
                config_file = image_dir / "container.json"
                blobs = [(f"sha256:{digest}", None, f"{digest}.layer") for digest in reversed(ancestry)]
            else:
                return None
            # A same-size rewrite within one filesystem timestamp tick may
            # leave both ctime and mtime unchanged. Cache only settled layers.
            cache_before_ns = time.time_ns() - 1_000_000_000
            for digest, size, filename in blobs:
                algorithm, _, value = digest.partition(":")
                if algorithm != "sha256" or not _SHA256.fullmatch(value):
                    return None
                blob_path = image_dir / filename
                target = blob_path.resolve(strict=True)
                if not blob_path.is_symlink() or target != self.repo / "layers" / filename or not target.is_file():
                    return None
                with target.open("rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or (size is not None and size != info.st_size):
                        return None
                    signature = (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns)
                    with self._verified_lock:
                        cached = self._verified_blobs.get(target) == signature
                    if not cached:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != value:
                            return None
                        if info.st_ctime_ns < cache_before_ns:
                            with self._verified_lock:
                                self._verified_blobs[target] = signature
            raw_config = config_file.read_bytes()
            if (image_dir / "v1").is_file():
                # OCI archive 导入以无算法前缀的文件名保存 blob。
                expected = config_file.resolve(strict=True)
                if (
                    expected.parent != self.repo / "layers"
                    or expected.name != hashlib.sha256(raw_config).hexdigest() + ".layer"
                ):
                    return None
            cfg = json.loads(raw_config)
            machine = platform.machine()
            host_arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
            if not isinstance(cfg["config"], dict) or cfg.get("os") != "linux" or cfg.get("architecture") != host_arch:
                return None
            config_digest = hashlib.sha256(raw_config).hexdigest()
            layer_digests = [digest for digest, _, _ in blobs if digest != f"sha256:{config_digest}"]
            identity = [config_digest, *layer_digests]
            return hashlib.sha256(json.dumps(identity).encode()).hexdigest(), cfg["config"]
        except (FileNotFoundError, KeyError, TypeError, AttributeError, ValueError):
            return None
        except OSError as exc:
            raise TaskExecutionError(f"无法读取 udocker 镜像 {image}: {exc}") from exc

    def _image_lock_path(self, image: str) -> Path:
        repo, tag = self._image_parts(image)
        digest = hashlib.sha256(f"{repo}:{tag}".encode()).hexdigest()[:32]
        return self.image_locks_dir / f"{digest}.lock"

    async def image_exists(self, image: str) -> bool:
        # 只读探测不进锁：容器解包或镜像拉取期间也要能及时回答 Manager 的 10 秒探针。
        return await asyncio.to_thread(self._read_image, image) is not None

    async def pull_image(
        self,
        image: str,
        cancel_event: asyncio.Event | None = None,
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        on_phase: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        repo, tag = self._image_parts(image)
        if await asyncio.to_thread(self._read_image, image) is not None:
            _cancelled(cancel_event)
            return
        # 拉取串行化：udocker 会把共享层直接写入 layers 目录，并发拉取可能互相覆盖；
        # 同一镜像的拉取与实例创建共用镜像级锁，不同镜像的部署互不阻塞。
        if on_phase:
            await on_phase(PullImageStage.PULL_WAIT)
        async with _locked(self.state_dir / "pull.lock", cancel_event):
            async with _locked(self._image_lock_path(image), cancel_event):
                _cancelled(cancel_event)
                if await asyncio.to_thread(self._read_image, image) is None:
                    new_tag = not os.path.lexists(self.repo / "repos" / repo / tag)

                    async def progress(stage, done, total):
                        if on_progress and stage == "download":
                            await on_progress(done, total)
                        elif on_phase and stage == "verify":
                            await on_phase(PullImageStage.PULL_VERIFY)

                    token = _progress.set(progress)
                    try:
                        await self._cli("pull", f"{repo}:{tag}", cancel_event=cancel_event)
                    finally:
                        _progress.reset(token)
                    if await asyncio.to_thread(self._read_image, image) is None:
                        raise TaskExecutionError(f"udocker 镜像 {image} 缺少完整的镜像配置或内容失败校验")
                    if new_tag:
                        await asyncio.to_thread(self._record_download, f"{repo}:{tag}")
                _cancelled(cancel_event)

    def _tag_fingerprint(self, directory: Path) -> str:
        """只接受 udocker 拉取的 v2 标签。rmi 会递归删除标签及其指向的未共享层。"""
        layers = self.repo / "layers"
        for path in (directory, layers, self.image_locks_dir):
            if path.resolve(strict=True) != path:
                raise ValueError("镜像仓库含软链接")
        # 注销时不重新读取数 GB 镜像层。原始内容已在拉取完成后由 _read_image 校验。
        fingerprint = hashlib.sha256()

        def record_file(path: Path):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise ValueError("镜像文件归属异常")
            fingerprint.update(f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_ctime_ns}\n".encode())

        metadata = ("TAG", "v2", "manifest")
        for filename in metadata:
            record_file(directory / filename)
        manifest = directory / "manifest"
        content = manifest.read_bytes()
        data = json.loads(content)
        blobs = {item["digest"] for item in [data["config"], *data["layers"]]}
        if set(os.listdir(directory)) != set(metadata) | blobs:
            raise ValueError("镜像受保护或包含未知文件")
        for digest in sorted(blobs):
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
                raise ValueError("镜像层名称异常")
            target = layers / digest
            expected = Path(os.path.relpath(target, directory))
            if (directory / digest).readlink() != expected:
                raise ValueError("镜像层链接异常")
            record_file(target)
        fingerprint.update(content)
        return fingerprint.hexdigest()

    def _record_download(self, image: str) -> None:
        try:
            identity = Path(settings.node_id_file)
            if identity.is_symlink():
                return
            node_id = identity.read_text().strip() if identity.is_file() else settings.node_id
            if not node_id or (settings.node_id and settings.node_id != node_id) or self._repo_path != self.repo:
                return
            repo, tag = self._image_parts(image)
            fingerprint = self._tag_fingerprint(self.repo / "repos" / repo / tag)
            marker = self._image_lock_path(image).with_suffix(".json")
            if not os.path.lexists(marker.with_suffix(".tmp")):
                _write_json(marker, _DownloadedImage(node_id=node_id, image=image, fingerprint=fingerprint))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            log.warning("无法记录镜像 %s 的归属，注销时将保留该镜像", image, exc_info=True)

    async def remove_downloaded_images(self, node_id: str, *, warnings: list[str] | None = None) -> tuple[int, int]:
        """仅回收本节点拉取且未被替换的镜像，返回删除和跳过的数量。"""
        removed = skipped = 0
        if not node_id or self._repo_path != self.repo or self.image_locks_dir.resolve() != self.image_locks_dir:
            return 0, 0
        for marker in sorted(self.image_locks_dir.glob("*.json")):
            removing = False
            try:
                if not stat.S_ISREG(marker.lstat().st_mode):
                    raise ValueError("镜像归属记录异常")
                owner = _DownloadedImage.model_validate_json(marker.read_bytes())
                if owner.node_id != node_id:
                    continue
                repo, tag = self._image_parts(owner.image)
                lock = self._image_lock_path(owner.image)
                if owner.image != f"{repo}:{tag}" or marker != lock.with_suffix(".json"):
                    raise ValueError("镜像归属记录不匹配")
                # 与 pull_image 和随包 udocker 的共享层传输保持同一加锁顺序，遇忙保留。
                async with (
                    _locked(self.state_dir / "pull.lock", wait=False),
                    _locked(lock, wait=False),
                    _locked(self.repo / "layers/.llmpod-download.lock", wait=False),
                ):
                    directory = self.repo / "repos" / repo / tag
                    if await asyncio.to_thread(self._tag_fingerprint, directory) != owner.fingerprint:
                        raise ValueError("镜像已变化")
                    containers = self.repo / "containers"
                    if containers.is_symlink() or (containers.exists() and any(containers.iterdir())):
                        raise ValueError("仍有 udocker 实例")
                    # udocker rmi 检查其他标签的引用，只删除不再共享的镜像层。
                    removing = True
                    await self._cli("rmi", owner.image)
                    if os.path.lexists(directory):
                        raise ValueError("镜像删除未完成")
                    marker.unlink()
                    removed += 1
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, TaskExecutionError) as exc:
                if removing and warnings is not None:
                    warnings.append(f"镜像 {owner.image} 清理可能不完整，请核对节点日志")
                else:
                    skipped += 1
                log.warning("镜像未能完成清理 %s，%s", marker.name, exc)
        return removed, skipped

    def _validate_spec(self, spec: DeploySpec) -> list[int]:
        indices = []
        if spec.runtime == "ascend":
            if self.exec_mode not in _PROOT_MODES:
                raise TaskExecutionError("udocker 昇腾推理需要 P1 或 P2 模式")
            # 选卡只认调度器下发的设备列表，镜像和自定义 env 均不能改变分配。
            indices = [
                int(m[1])
                for device in spec.extra_devices or []
                if (m := re.fullmatch(r"/dev/davinci(\d+):/dev/davinci\1:rwm", device))
            ]
            if (
                not indices
                or len(set(indices)) != len(indices)
                or spec.gpus is not None
                or spec.extra_devices != ascend_devices(indices)
                or spec.driver_mounts != ASCEND_DRIVER_MOUNTS
            ):
                raise TaskExecutionError("udocker 昇腾设备或驱动挂载与标准部署规格不符")
        if (
            spec.network_mode not in (None, "host")
            or any(str(container) != host for host, container in (spec.ports or {}).items())
            or spec.ipc not in (None, "host")
            or (spec.shm_size and spec.ipc != "host")
            or spec.restart_policy not in (None, "no")
            or spec.runtime not in (None, "nvidia", "ascend")
            or spec.privileged
            or spec.cap_add
            or (not indices and (spec.extra_devices or spec.driver_mounts))
        ):
            raise TaskExecutionError("udocker 要求外层网络、IPC 和设备权限，部署规格包含无法映射的 Docker 选项")
        for index in spec.gpus or []:
            if index < 0:
                raise TaskExecutionError("无效的 udocker GPU 索引")

        return indices

    def _run_command(
        self,
        spec: DeploySpec,
        config: dict,
        workdir: Path,
        instance_id: str,
    ) -> tuple[list[str], dict[str, str]]:
        entrypoint = (config.get("Entrypoint") or []) if spec.entrypoint is None else spec.entrypoint
        args = (config.get("Cmd") or []) if spec.args is None else spec.args
        command = [*entrypoint, *args]
        if not command or any(not token for token in command):
            raise TaskExecutionError("udocker 需要可执行入口且无法保留空 argv 元素")
        env = dict(item.split("=", 1) for item in config.get("Env") or [])
        env.update(spec.env or {})
        if spec.gpus is None:
            env["CUDA_VISIBLE_DEVICES"] = ""
        elif spec.gpus:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(index) for index in spec.gpus)
            env.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
        else:
            env.pop("CUDA_VISIBLE_DEVICES", None)
        if any(
            not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key)
            or "\n" in value
            or "\r" in value
            or "\x00" in value
            or value.strip() != value
            for key, value in env.items()
        ):
            raise TaskExecutionError("udocker 环境变量包含无法保留的值或名称")
        env_file = workdir / "env"
        options = ["run", "--pull=never", "--nobanner", "--nometa", f"--env-file={env_file}"]
        if self.exec_mode in _PROOT_MODES:
            # FlashInfer reopens CUDA libraries at the absolute paths reported by /proc/self/maps.
            root = self.repo / "containers" / instance_id / "ROOT"
            options.append(f"--volume={root}:{root}")
            if spec.runtime == "ascend":
                # 已由平台直通 /dev，PRoot 只需映射平台上的驱动文件。
                for path in (ASCEND_DRIVER, *ASCEND_TOOLS):
                    if Path(path).exists():
                        options.append(f"--volume={path}:{path}")
                # 平台容器的 /dev/shm 常只有 64 MiB，PRoot 无权扩大 tmpfs。
                options.append(f"--volume={workdir / 'shm'}:/dev/shm")
            if spec.gpus is not None:
                # NVIDIA setup copies driver libraries without adding them to the image's ldconfig cache.
                cpu = "aarch64" if platform.machine() in ("aarch64", "arm64") else "x86_64"
                for driver_dir in (f"/usr/lib/{cpu}-linux-gnu", "/usr/lib64"):
                    if (root / driver_dir.lstrip("/") / "libcuda.so.1").is_file():
                        paths = [path for path in env.get("LD_LIBRARY_PATH", "").split(":") if path]
                        paths.append(driver_dir)
                        env["LD_LIBRARY_PATH"] = ":".join(dict.fromkeys(paths))
                        break
        if config.get("WorkingDir"):
            options.append(f"--workdir={config['WorkingDir']}")
        if config.get("User"):
            options.append(f"--user={config['User']}")
        for host, target in (spec.volumes or {}).items():
            host = model_host_path(host, settings)
            if not Path(host).is_absolute() or not Path(target).is_absolute() or ":" in host or ":" in target:
                raise TaskExecutionError("udocker 卷须为节点可见的绝对路径")
            options.append(f"--volume={host}:{target}")
        return [self.executable, *options, instance_id, *command], env

    @staticmethod
    def _alias(name: str, key: str) -> str:
        return "lp-" + hashlib.sha256(f"{name}:{key}".encode()).hexdigest()[:32]

    def _instance_id(self, alias: str, containers: Path | None = None) -> str | None:
        path = (containers or self.repo / "containers") / alias
        if path.is_symlink():
            instance_id = path.readlink().name
            if _INSTANCE_ID.fullmatch(instance_id):
                if path.resolve() == path.parent / instance_id and path.is_dir():
                    return instance_id
        elif not path.exists():
            return None
        raise TaskExecutionError(f"udocker 实例别名异常: {alias}")

    def _instance_ready(self, instance_id: str, nvidia: bool) -> bool:
        container = self.repo / "containers" / instance_id
        root = container / "ROOT"
        try:
            return (
                root.is_dir()
                and (container / "container.json").is_file()
                and (container / "execmode").read_text().strip() == self.exec_mode
                and (self.exec_mode in _PROOT_MODES or Path((container / "root.path").read_text().strip()) == root)
                and (not nvidia or (container / "nvidia").is_file())
            )
        except FileNotFoundError:
            return False

    async def _remove_instance(self, alias: str, instance_id: str | None = None) -> None:
        targets: list[str] = []
        found = self._instance_id(alias)
        if found:
            targets.append(found)
        if instance_id and instance_id not in targets and _INSTANCE_ID.fullmatch(instance_id):
            container = self.repo / "containers" / instance_id
            if container.is_dir() and not container.is_symlink():
                targets.append(instance_id)
        for target in targets:
            await self._cli("rm", "-f", target)

    async def _create_instance(self, spec: DeploySpec, alias: str, event: asyncio.Event) -> str:
        # udocker only publishes --name AFTER extracting all layers. A private
        # containers directory lets us reclaim even an unnamed, partial ROOT
        # without touching a concurrent manual udocker create.
        containers = self.repo / "containers"
        containers.mkdir(exist_ok=True)
        stage = tempfile.TemporaryDirectory(dir=self.tmp_dir, prefix="create-")
        try:
            root = Path(stage.name)
            await self._cli("create", f"--name={alias}", spec.image, cancel_event=event, containers=root)
            _cancelled(event)
            instance_id = self._instance_id(alias, root)
            if instance_id is None:
                raise TaskExecutionError(f"udocker create 未生成实例 {alias}")
            instance = root / instance_id
            if not (instance / "ROOT").is_dir() or not (instance / "container.json").is_file():
                raise TaskExecutionError(f"udocker create 未生成完整实例 {alias}")
            # setup must see the final path (F modes store absolute paths).
            dest = containers / instance_id
            if dest.exists() or dest.is_symlink():
                raise TaskExecutionError(f"udocker 实例 ID 已被占用: {instance_id}")
            instance.rename(dest)
            try:
                (containers / alias).symlink_to(instance_id)
            except OSError:
                dest.rename(instance)
                raise
            return instance_id
        finally:
            await asyncio.to_thread(stage.cleanup)

    async def _prepare_instance(
        self, spec: DeploySpec, alias: str, nvidia: bool, event: asyncio.Event, old_instance_id: str | None = None
    ) -> str:
        await self._remove_instance(alias, old_instance_id)
        await _notify(InstanceStage.UNPACK)
        instance_id = await self._create_instance(spec, alias, event)
        try:
            container = self.repo / "containers" / instance_id
            options = ["setup", f"--execmode={self.exec_mode}"]
            if nvidia:
                options.append("--nvidia")
            await _notify(InstanceStage.GPU if nvidia else InstanceStage.SETUP)
            await self._cli(*options, instance_id, cancel_event=event)
            _cancelled(event)
            if nvidia and not (container / "nvidia").is_file():
                raise TaskExecutionError("udocker setup 未检测到 NVIDIA 驱动配置")
            # udocker 1.3.17 returns early when P1 already is the default.
            # Pin the mode for later launches even if the CLI default changes.
            if self.exec_mode == "P1" and not (container / "execmode").exists():
                with (container / "execmode").open("x") as mode:
                    mode.write("P1")
            if not self._instance_ready(instance_id, nvidia):
                raise TaskExecutionError(f"udocker setup 未完成执行模式 {self.exec_mode} 的配置")
            return instance_id
        except Exception:
            await self._remove_instance(alias)
            raise

    async def _launch(self, workdir: Path, lock: int, command: list[str]) -> None:
        path = workdir / "run.json"
        try:
            with (workdir / "run.log").open("wb") as logs:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        "from llmpod.apps.node.deployers.udocker import _supervise; "
                        "import sys; _supervise(int(sys.argv[1]), *sys.argv[2:])",
                        str(lock),
                        str(path),
                        *command,
                    ],
                    env=self._env(),
                    stdin=subprocess.DEVNULL,
                    stdout=logs,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    pass_fds=(lock,),
                )
        except OSError as exc:
            raise TaskExecutionError(f"udocker 运行器启动失败: {exc}") from exc
        threading.Thread(target=process.wait, daemon=True).start()
        while not path.is_file():
            if process.poll() is not None:
                if path.is_file():
                    break
                raise TaskExecutionError("udocker 运行器未登记进程组，见实例运行日志")
            await asyncio.sleep(0.025)

    async def _stop(self, workdir: Path, timeout: int) -> None:
        run = _read_record(workdir / "run.json", _Run)
        if run is None or not await asyncio.to_thread(_running, run):
            return
        # 进程组检查可能遍历整个 /proc。发信号期间若取消，先等待该操作完成再释放实例锁。
        await finish_cleanup(asyncio.to_thread(_signal_workload, run, signal.SIGTERM))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(timeout, 0)
        while loop.time() < deadline:
            if not await asyncio.to_thread(_running, run):
                return
            await asyncio.sleep(0.05)
        if await asyncio.to_thread(_running, run):
            await finish_cleanup(asyncio.to_thread(_signal_workload, run, signal.SIGKILL))
            for _ in range(100):
                if not await asyncio.to_thread(_running, run):
                    return
                await asyncio.sleep(0.05)
            raise TaskExecutionError(f"udocker 进程组 {run.pid} 未停止")

    async def _deploy(self, spec: DeploySpec, event: asyncio.Event) -> DeployResult:
        indices = self._validate_spec(spec)
        if indices:
            if not Path(ASCEND_DRIVER, "lib64").is_dir():
                raise TaskExecutionError("平台缺少 /usr/local/Ascend/driver/lib64")
        workdir = self._workdir(spec.name)
        workdir.mkdir(mode=0o700, exist_ok=True)
        state_path = workdir / "workload.json"
        async with _locked(workdir / "lock", event) as lock:
            _cancelled(event)
            state = _read_record(state_path, _Workload) or _Workload(labels=spec.labels or {})
            async with _locked(self._image_lock_path(spec.image), event, shared=True):
                _cancelled(event)
                image = await asyncio.to_thread(self._read_image, spec.image)
                _cancelled(event)
                if image is None:
                    raise TaskExecutionError(f"udocker 镜像 {spec.image} 尚未完整拉取")
                fingerprint, config = image
                nvidia = spec.gpus is not None
                key = hashlib.sha256(json.dumps([spec.image, fingerprint, self.exec_mode, nvidia]).encode()).hexdigest()
                alias = self._alias(spec.name, key)
                instance_id = state.instances.get(key)
                found_id = self._instance_id(alias)
                if instance_id is None or instance_id != found_id or not self._instance_ready(instance_id, nvidia):
                    if key not in state.instances and found_id is not None:
                        raise TaskExecutionError(f"udocker 实例别名已被占用: {alias}")
                    if instance_id is not None and state.active == key:
                        await self._stop(workdir, 10)
                    old_instance_id = instance_id
                    state.instances[key] = None
                    _write_json(state_path, state)
                    try:
                        instance_id = await self._prepare_instance(spec, alias, nvidia, event, old_instance_id)
                    except TaskCancelled:
                        del state.instances[key]
                        if state.active == key:
                            state.active = state.spec_hash = None
                        if state.instances:
                            _write_json(state_path, state)
                        else:
                            state_path.unlink()
                        raise
                    state.instances[key] = instance_id
                    _write_json(state_path, state)
            if indices:
                try:
                    selection = await asyncio.to_thread(udocker_ascend_env, indices, assigned_uuids(spec))
                except (OSError, subprocess.SubprocessError, ValueError) as exc:
                    raise TaskExecutionError(f"无法映射昇腾设备，请检查 npu-smi info -m：{exc}") from exc
                spec = spec.model_copy(update={"env": {**(spec.env or {}), **selection}})
            spec_hash = hashlib.sha256(
                json.dumps(spec.model_dump(), sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            run = _read_record(workdir / "run.json", _Run)
            if run is not None and _service_running(run) and state.active == key and state.spec_hash == spec_hash:
                return DeployResult(success=True, container_name=spec.name)
            command, env = self._run_command(spec, config, workdir, instance_id)
            await self._stop(workdir, 10)
            _cancelled(event)
            if indices:
                shm = workdir / "shm"
                if shm.exists():
                    await finish_cleanup(asyncio.to_thread(shutil.rmtree, shm))
                    _cancelled(event)
                shm.mkdir(mode=0o700)
            with os.fdopen(os.open(workdir / "env", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
                for env_key, value in env.items():
                    stream.write(f"{env_key}={value}\n")
            # Readers must never see a previous run under the next engine's labels.
            (workdir / "run.json").unlink(missing_ok=True)
            state.active, state.spec_hash = key, spec_hash
            state.labels = spec.labels or {}
            _write_json(state_path, state)
            await _notify(InstanceStage.LAUNCH)
            await self._launch(workdir, lock, command)
            if event.is_set():
                await self._stop(workdir, 10)
                _cancelled(event)
        return DeployResult(success=True, container_name=spec.name)

    async def deploy(
        self,
        spec: DeploySpec,
        *,
        cancel_event: asyncio.Event | None = None,
        on_progress: _ProgressCallback | None = None,
    ) -> DeployResult:
        token = _progress.set(on_progress) if on_progress is not None else None
        try:
            event = cancel_event if cancel_event is not None else asyncio.Event()
            task = asyncio.create_task(self._deploy(spec, event))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                event.set()
                with suppress(TaskCancelled):
                    while not task.done():
                        try:
                            await asyncio.shield(task)
                        except asyncio.CancelledError:
                            continue
                    task.result()
                raise
        finally:
            if token is not None:
                _progress.reset(token)

    async def stop(self, name: str, timeout: int = 10) -> StopResult:
        directory = self._workdir(name)
        if directory.is_dir():
            async with _locked(directory / "lock"):
                await self._stop(directory, timeout)
        return StopResult(success=True, container_name=name)

    async def remove(self, name: str, force: bool = False) -> RemoveResult:
        directory = self._workdir(name)
        state_path = directory / "workload.json"
        if not directory.is_dir():
            return RemoveResult(success=True, removed=False, container_name=name)
        async with _locked(directory / "lock"):
            state = _read_record(state_path, _Workload)
            if state is None:
                return RemoveResult(success=True, removed=False, container_name=name)
            run = _read_record(directory / "run.json", _Run)
            if not force and run is not None and await asyncio.to_thread(_running, run):
                raise TaskExecutionError(f"udocker 实例 {name} 仍在运行")
            await self._stop(directory, 10)
            for key, instance_id in state.instances.items():
                await self._remove_instance(self._alias(name, key), instance_id)
            if (directory / "shm").exists():
                await finish_cleanup(asyncio.to_thread(shutil.rmtree, directory / "shm"))
            for filename in ("run.json", "run.log", "env"):
                (directory / filename).unlink(missing_ok=True)
            state_path.unlink()
            return RemoveResult(success=True, removed=True, container_name=name)

    @staticmethod
    def _state(directory: Path) -> ContainerState:
        run = _read_record(directory / "run.json", _Run)
        if run is None:
            return ContainerState(Status="created")
        running = _service_running(run)
        return ContainerState(
            Status="running" if running else "exited",
            Running=running,
            ExitCode=0 if running else (run.exit_code if run.exit_code is not None else 137),
        )

    @classmethod
    def _snapshot(cls, directory: Path) -> tuple[_Workload, ContainerState] | None:
        # Both records are atomically replaced. The writer retires run.json
        # before switching labels. Retry if the workload changed across a read.
        path = directory / "workload.json"
        for _ in range(3):
            workload = _read_record(path, _Workload)
            if workload is None:
                return None
            status = cls._state(directory)
            if workload == _read_record(path, _Workload):
                return workload, status
        raise TaskExecutionError(f"udocker 实例状态正在切换: {directory.name}")

    async def inspect(self, name: str) -> ContainerState:
        snapshot = self._snapshot(self._workdir(name))
        if snapshot is None:
            raise ContainerGone(f"udocker 实例不存在: {name}")
        return snapshot[1]

    async def list(self, label_filter: list[str] | None = None, all: bool = True) -> list[ContainerSummary]:
        results = []
        for directory in self.runtime_dir.iterdir():
            if not directory.is_dir():
                continue
            snapshot = self._snapshot(directory)
            if snapshot is None:
                continue
            state, status = snapshot
            if not all and not status.Running:
                continue
            for label in label_filter or []:
                key, separator, value = label.partition("=")
                if key not in state.labels or (separator and state.labels[key] != value):
                    break
            else:
                results.append(
                    ContainerSummary(
                        name=directory.name,
                        id=state.instances.get(state.active) or "",
                        state=status.Status,
                        labels=state.labels,
                    )
                )
        return results

    async def logs(self, name: str, tail: int = 200) -> str:
        try:
            with (self._workdir(name) / "run.log").open("rb") as stream:
                _tail_start(stream, tail)
                return stream.read().decode(errors="replace")
        except FileNotFoundError:
            return ""

    async def tail_log(self, name: str, lines: int = 20) -> AsyncIterator[str]:
        directory = self._workdir(name)
        try:
            stream = (directory / "run.log").open("rb")
        except FileNotFoundError:
            return
        with stream:
            _tail_start(stream, lines)
            while True:
                line = stream.readline()
                if line:
                    yield line.decode(errors="replace")
                elif not self._state(directory).Running:
                    return
                else:
                    await asyncio.sleep(0.2)
