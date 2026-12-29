"""Docker 在线注销。镜像归属按首次拉取时的 ID 核验，模型按下载清单核验。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile

from llmpod.apps.node.deployers.docker_client import get_docker_client
from llmpod.apps.node.ops.model_cleanup import remove_downloaded_models
from llmpod.apps.node.upgrader import self_container_id
from llmpod.config.settings import settings
from llmpod.tunnel.schemas.cleanup import NodeCleanup, NodeCleanupReport
from llmpod.utils.docker_naming import LABEL_MANAGED, LABEL_NODE_ID

log = logging.getLogger(__name__)
_MOUNTINFO = Path("/proc/self/mountinfo")
_SHA256 = re.compile("sha256:[0-9a-f]{64}")


def _identity() -> tuple[Path, str]:
    identity = Path(settings.node_id_file).absolute()
    data = identity.parent
    if (
        settings.deployer_type.strip().lower() != "docker"
        or not os.environ.get("LLMPOD_NODE_CONTAINER_NAME")
        or not os.environ.get("LLMPOD_NODE_IMAGE")
        or identity.resolve(strict=True) != identity
        or not identity.is_file()
        or identity != data.parent / "data/node_id"
        or Path(settings.node_task_db).absolute().parent != data
    ):
        raise ValueError("无法核实 Docker 节点数据目录")
    node_id = identity.read_text().strip()
    if not node_id or (settings.node_id and settings.node_id != node_id):
        raise ValueError("Docker 节点身份不一致")
    return data, node_id


def _marker(data: Path, image_id: str) -> Path:
    if not _SHA256.fullmatch(image_id):
        raise ValueError("无效的镜像 ID")
    return data / f"downloaded-image-{image_id[7:]}.json"


@dataclass
class ImagePull:
    """只登记拉取前标签和镜像 ID 均不存在、且 daemon 确认下载的镜像。"""

    node_id: str
    existing: set[str]
    digest: str = ""
    downloaded: bool = False

    @classmethod
    def begin(cls, image: str) -> ImagePull | None:
        try:
            _, node_id = _identity()
            if "@" in image or image == os.environ["LLMPOD_NODE_IMAGE"]:
                return None
            images = get_docker_client().api.images(all=True)
            if any(image in (item.get("RepoTags") or []) for item in images):
                return None
            return cls(node_id, {item["Id"] for item in images})
        except Exception:
            log.warning("无法核实已有镜像，跳过登记 %s", image, exc_info=True)
            return None

    def observe(self, chunk: dict) -> None:
        status = chunk.get("status")
        if not isinstance(status, str):
            return
        if status.startswith("Digest: "):
            self.digest = status.removeprefix("Digest: ")
        if status.startswith("Status: Downloaded newer image for "):
            self.downloaded = True

    def record(self, image: str) -> None:
        if not self.downloaded or not _SHA256.fullmatch(self.digest):
            return
        try:
            data, node_id = _identity()
            current = get_docker_client().images.get(image)
            digests = current.attrs.get("RepoDigests") or []
            if node_id != self.node_id or current.id in self.existing or len(current.tags) != 1:
                return
            if len(digests) != 1 or not digests[0].endswith("@" + self.digest):
                return
            # daemon 会规范化 docker.io 前缀及默认标签，保存实际返回的标签。
            marker = _marker(data, current.id)
            with tempfile.NamedTemporaryFile("w", dir=data, delete_on_close=False) as tmp:
                json.dump({"node_id": node_id, "id": current.id, "tag": current.tags[0], "digest": digests[0]}, tmp)
                tmp.close()
                Path(tmp.name).replace(marker)
        except Exception:
            log.warning("无法核实镜像归属，注销时将保留 %s", image, exc_info=True)


def _remove_images(cli, data: Path, node_id: str, containers: list, report: NodeCleanupReport) -> None:
    # 包括已停止的第三方容器和正在运行的本节点容器。
    used = {container.attrs["Image"] for container in containers}
    for marker in data.glob("downloaded-image-*.json"):
        try:
            info = marker.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise ValueError("镜像记录非节点私有文件")
            owner = json.loads(marker.read_bytes())
            if owner["node_id"] != node_id:
                continue
            image_id = owner["id"]
            if marker != _marker(data, image_id) or image_id in used or owner["tag"] == os.environ["LLMPOD_NODE_IMAGE"]:
                raise ValueError("镜像仍被使用或记录不匹配")
            current = cli.images.get(image_id)
            if (
                current.id != image_id
                or current.tags != [owner["tag"]]
                or current.attrs["RepoDigests"] != [owner["digest"]]
            ):
                raise ValueError("镜像内容或标签发生变化")
            # 不按可变标签删除。并发新增容器/其他标签时让 daemon 拒绝删除，不级联清理父镜像。
            cli.images.remove(image_id, force=False, noprune=True)
            report.images_removed += 1
        except Exception as exc:
            report.images_retained += 1
            log.warning("注销时保留镜像 %s，%s", marker.name, exc)
            continue
        try:
            marker.unlink()
        except OSError:
            report.warnings.append("镜像已删除，但未能清理下载记录")


def _private_mount(me, containers: list, root: Path) -> dict:
    """核对节点挂载目录。数据卷和模型目录都不应被其他容器或额外挂载复用。"""
    if not root.is_absolute() or root == root.parent or root.resolve(strict=True) != root:
        raise ValueError("节点挂载路径无效")
    # 防止同设备 bind 挂载落入下载目录。宿主路径只用于同 Docker daemon 内比对，不在容器里 resolve。
    mountpoints = []
    for line in _MOUNTINFO.read_text(errors="surrogateescape").splitlines():
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
        if Path(path).is_relative_to(root):
            # daemon 看不到其他机器的挂载。网络文件系统或未知类型保守保留。
            filesystem = line.split(" - ", 1)[1].split()[0]
            if filesystem not in {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "tmpfs", "overlay"}:
                raise ValueError("无法核实文件系统是否共享")
            mountpoints.append(Path(path))
    if mountpoints != [root]:
        raise ValueError(f"未找到挂载或目录中有子挂载 {root}")
    mounts = [mount for mount in me.attrs["Mounts"] if Path(mount["Destination"]) == root]
    if len(mounts) != 1 or mounts[0]["Type"] not in {"bind", "volume"} or not mounts[0]["RW"]:
        raise ValueError(f"节点挂载异常 {root}")
    target = mounts[0]
    host = Path(target["Source"])
    if not host.is_absolute() or host == host.parent or ".." in host.parts:
        raise ValueError("节点挂载源路径无效")
    for container in containers:
        for mount in container.attrs["Mounts"]:
            if mount is target or mount["Type"] not in {"bind", "volume"}:
                continue
            source = Path(mount["Source"])
            if not source.is_absolute() or ".." in source.parts:
                raise ValueError("无法识别挂载源")
            if source.is_relative_to(host) or host.is_relative_to(source):
                raise ValueError(f"目录可能与其他挂载共享 {root}")
    return target


def _cleanup(cleanup: NodeCleanup, report: NodeCleanupReport) -> None:
    data, node_id = _identity()
    if cleanup.node_id != node_id:
        raise ValueError("注销请求与节点身份不一致")
    cli = get_docker_client()
    container_id = self_container_id(cli)
    if not container_id:
        raise ValueError("无法识别 Docker 节点容器")
    containers = cli.containers.list(all=True)
    me = next(c for c in containers if c.id == container_id)
    if me.name != os.environ["LLMPOD_NODE_CONTAINER_NAME"] or me.labels.get("llmpod.node") != "true":
        raise ValueError("节点容器与安装信息不一致")
    _private_mount(me, containers, data)
    # 已停止的托管容器也会占用模型和镜像；先按 ID 非强制删除。遇到活跃实例时保留数据。
    owned = []
    for container in containers:
        if container.id != me.id and container.labels.get(LABEL_MANAGED) == "true":
            if container.labels.get(LABEL_NODE_ID) == node_id:
                owned.append(container)
    if any(c.status not in {"exited", "created", "dead"} for c in owned):
        raise ValueError("存在活跃推理实例")
    for container in owned:
        container.remove(force=False)
    if owned:
        containers = cli.containers.list(all=True)
        me = next(c for c in containers if c.id == container_id)
        _private_mount(me, containers, data)
    if cleanup.model_dirs:
        try:
            store = Path(settings.model_store_dir)
            mount = _private_mount(me, containers, store)
            host = Path(settings.model_host_store_dir or settings.model_store_dir)
            if mount["Type"] != "bind" or Path(mount["Source"]) != host:
                raise ValueError("模型挂载与安装配置不一致")
            # 就地导入记录可能使用宿主路径。两种写法都要参与父子目录和共享副本检查。
            protected = list(cleanup.protected_dirs)
            if host != store:
                for item in cleanup.protected_dirs:
                    path = Path(item)
                    if path.is_relative_to(host):
                        protected.append(str(store / path.relative_to(host)))
                    elif host.is_relative_to(path):
                        protected.append(str(store))
            report.models_removed, report.models_retained = remove_downloaded_models(
                data.parent, node_id, cleanup.model_dirs, protected, warnings=report.warnings
            )
        except Exception:
            log.exception("注销时保留 Docker 模型目录")
            report.models_retained = len(cleanup.model_dirs)
            report.warnings.append("无法确认模型挂载独占，已保留模型文件")
    if cleanup.images:
        _remove_images(cli, data, node_id, containers, report)


async def cleanup_docker_downloads(cleanup: NodeCleanup) -> NodeCleanupReport:
    """在节点容器退出前核对归属，仅清理本次明确勾选的数据。"""
    report = NodeCleanupReport()
    if not cleanup.model_dirs and not cleanup.images:
        return report
    try:
        await asyncio.to_thread(_cleanup, cleanup, report)
    except Exception:
        log.exception("Docker 节点注销时无法核实下载数据")
        report.warnings.append("未能安全清理下载数据，请检查 Docker 节点日志和容器占用")
    return report
