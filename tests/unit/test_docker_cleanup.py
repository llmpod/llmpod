"""Docker 注销仅按本机归属记录回收下载物。测试不连接 Docker daemon。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from llmpod.apps.node.deployers import docker, docker_cleanup
from llmpod.apps.node.executors.ensure_model import EnsureModelExecutor
from llmpod.apps.node.models import LocalTask
from llmpod.config.settings import settings
from llmpod.tunnel.schemas.cleanup import NodeCleanup
from llmpod.tunnel.schemas import MANIFEST_FILE_NAME
from llmpod.utils.docker_naming import LABEL_MANAGED, LABEL_NODE_ID

TAG = "example/engine:v1"
IMAGE_ID = "sha256:" + "a" * 64
DIGEST = "sha256:" + "d" * 64
PULL = [{"status": f"Digest: {DIGEST}"}, {"status": f"Status: Downloaded newer image for {TAG}"}]


def _other_container(node="other", status="exited"):
    return SimpleNamespace(
        id="other",
        labels={LABEL_MANAGED: "true", LABEL_NODE_ID: node},
        status=status,
        attrs={"Image": IMAGE_ID, "Mounts": []},
        remove=Mock(),
    )


@pytest.fixture
def node(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "node_id").write_text("n1")
    root = tmp_path / "models"
    root.mkdir()
    monkeypatch.setenv("LLMPOD_NODE_CONTAINER_NAME", "llmpod-node")
    monkeypatch.setenv("LLMPOD_NODE_IMAGE", "llmpod:beta")
    monkeypatch.setattr(settings, "node_id", "")
    monkeypatch.setattr(settings, "node_id_file", str(data / "node_id"))
    monkeypatch.setattr(settings, "node_task_db", str(data / "node_tasks.db"))
    monkeypatch.setattr(settings, "model_store_dir", str(root))
    monkeypatch.setattr(settings, "model_host_store_dir", "/host/store")
    monkeypatch.setattr(settings, "deployer_type", "docker")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        f"1 2 0:1 /host/store {root} rw - ext4 /dev/root rw\n2 3 0:1 /vol {data} rw - xfs /dev/root rw\n"
    )
    monkeypatch.setattr(docker_cleanup, "_MOUNTINFO", mountinfo)
    image = SimpleNamespace(id=IMAGE_ID, tags=[TAG], attrs={"RepoDigests": [f"example/engine@{DIGEST}"]})
    me = SimpleNamespace(
        name="llmpod-node",
        id="self",
        labels={"llmpod.node": "true"},
        attrs={
            "Image": "node-image",
            "Mounts": [
                {"Source": "/host/store", "Destination": str(root), "Type": "bind", "RW": True},
                {
                    "Source": "/var/lib/docker/volumes/data/_data",
                    "Destination": str(data),
                    "Type": "volume",
                    "RW": True,
                },
            ],
        },
    )
    cli = Mock()
    cli.api.images.return_value = []
    cli.api.pull.return_value = PULL
    cli.images.get.return_value = image
    cli.containers.list.return_value = [me]
    monkeypatch.setattr(docker, "get_docker_client", lambda: cli)
    monkeypatch.setattr(docker_cleanup, "get_docker_client", lambda: cli)
    monkeypatch.setattr(docker_cleanup, "self_container_id", lambda _: me.id)
    cleanup = NodeCleanup(node_id="n1", model_dirs={1: str(root / "example")}, images=True)
    return SimpleNamespace(data=data, root=root, image=image, me=me, cli=cli, cleanup=cleanup, mountinfo=mountinfo)


async def _download(node):
    task = LocalTask("t1", "ENSURE_MODEL", "MODEL_PLACEMENT", "model:1:n1", "n1", "PENDING")
    task.payload = {
        "model_id": 1,
        "source": "modelscope",
        "source_kind": "transformers_folder",
        "local_dir": node.cleanup.model_dirs[1],
    }

    async def download(payload, secrets, directory, report, cancel_event):
        directory.mkdir(exist_ok=True)
        (directory / "config.json").write_text("{}")
        (directory / "model.safetensors").write_bytes(b"weights")
        (directory / MANIFEST_FILE_NAME).write_text(json.dumps({"files": ["config.json", "model.safetensors"]}))

    report = AsyncMock()
    await EnsureModelExecutor(downloader=download, min_free_gb=0).execute(task, None, report, asyncio.Event())
    assert report.await_args.args[0] == "SUCCESS"
    await docker.DockerDeployer().pull_image(TAG)


@pytest.mark.parametrize("models,images", [(False, False), (True, False), (False, True), (True, True)])
async def test_docker_removes_only_authorized_files_and_images(node, models, images):
    await _download(node)
    manual = node.root / "example/notes"
    manual.write_text("keep")
    if not models:
        node.cleanup.model_dirs = None
    node.cleanup.images = images
    report = await docker_cleanup.cleanup_docker_downloads(node.cleanup)
    assert (report.models_removed, report.images_removed) == (int(models), int(images))
    assert not report.warnings
    assert manual.read_text() == "keep"
    assert (node.root / "example/model.safetensors").exists() is not models
    if images:
        node.cli.images.remove.assert_called_once_with(IMAGE_ID, force=False, noprune=True)
    else:
        node.cli.images.remove.assert_not_called()
    assert not (await docker_cleanup.cleanup_docker_downloads(node.cleanup)).images_removed
    assert node.cli.images.remove.call_count == int(images)


@pytest.mark.parametrize(
    "reason",
    [
        "preexisting",
        "manual",
        "host_alias",
        "host_parent",
        "host_child",
        "changed",
        "shared",
        "nested",
        "alias",
        "different_host",
        "network",
        "public_record",
    ],
)
async def test_docker_model_skips_do_not_block_image_cleanup(node, reason):
    if reason == "preexisting":
        (node.root / "example").mkdir()
        (node.root / "example/manual").touch()
    await _download(node)
    if reason == "manual":
        node.cleanup.protected_dirs.append(str(node.root / "example"))
    elif reason == "host_alias":
        node.cleanup.protected_dirs.append("/host/store/example")
    elif reason == "host_parent":
        node.cleanup.protected_dirs.append("/host")
    elif reason == "host_child":
        node.cleanup.protected_dirs.append("/host/store/example/nested")
    elif reason == "changed":
        (node.root / "example/config.json").write_text("changed")
    elif reason == "shared":
        other = _other_container()
        other.attrs = {"Image": "unrelated", "Mounts": [{"Type": "bind", "Source": "/host/store/example"}]}
        node.cli.containers.list.return_value.append(other)
    elif reason == "nested":
        with node.mountinfo.open("a") as stream:
            stream.write(f"1 2 0:1 /data {node.root}/example/sub rw - ext4 /dev/root rw\n")
    elif reason == "alias":
        node.me.attrs["Mounts"].append({"Type": "bind", "Source": "/host", "Destination": "/extra"})
    elif reason == "different_host":
        node.me.attrs["Mounts"][0]["Source"] = "/other"
    elif reason == "network":
        node.mountinfo.write_text(node.mountinfo.read_text().replace("ext4", "nfs4"))
    elif reason == "public_record":
        (node.data / "downloaded-model-1.json").chmod(0o644)
    report = await docker_cleanup.cleanup_docker_downloads(node.cleanup)
    assert report.models_retained == 1 and report.images_removed == 1
    assert (node.root / "example/model.safetensors").read_bytes() == b"weights"


@pytest.mark.parametrize("reason", ["tag", "id", "no_digest", "digest_changed", "cached", "inspect_error"])
async def test_docker_never_claims_existing_or_unconfirmed_image(node, reason):
    if reason == "tag":
        node.cli.api.images.return_value = [{"RepoTags": [TAG], "Id": "older"}]
    elif reason == "id":
        node.cli.api.images.return_value = [{"RepoTags": ["old"], "Id": IMAGE_ID}]
    elif reason == "no_digest":
        node.cli.api.pull.return_value = PULL[1:]
    elif reason == "digest_changed":
        node.image.attrs["RepoDigests"] = ["example/engine@other"]
    elif reason == "cached":
        node.cli.api.pull.return_value = PULL[:1]
    else:
        node.cli.api.images.side_effect = RuntimeError("cannot inspect")
    await docker.DockerDeployer().pull_image(TAG)
    assert not list(node.data.glob("downloaded-image-*.json"))
    await docker_cleanup.cleanup_docker_downloads(node.cleanup)
    node.cli.images.remove.assert_not_called()


@pytest.mark.parametrize("reason", ["used", "self", "sidecar", "retagged", "other_tag", "digest", "corrupt", "busy"])
async def test_docker_preserves_unverified_or_used_image(node, reason, monkeypatch):
    await docker.DockerDeployer().pull_image(TAG)
    if reason == "used":
        node.cli.containers.list.return_value.append(_other_container())
    elif reason == "self":
        node.me.attrs["Image"] = IMAGE_ID
    elif reason == "sidecar":
        monkeypatch.setenv("LLMPOD_NODE_IMAGE", TAG)
    elif reason == "retagged":
        node.image.tags = ["example/engine:v2"]
    elif reason == "other_tag":
        node.image.tags.append("other:v2")
    elif reason == "digest":
        node.image.attrs["RepoDigests"].append("another")
    elif reason == "corrupt":
        next(node.data.glob("downloaded-image-*.json")).write_text("bad")
    else:
        node.cli.images.remove.side_effect = RuntimeError("conflict")
    report = await docker_cleanup.cleanup_docker_downloads(node.cleanup)
    assert report.images_retained == 1 and not report.images_removed
    if reason != "busy":
        node.cli.images.remove.assert_not_called()


@pytest.mark.parametrize(
    "reason", ["wrong_id", "wrong_name", "wrong_label", "missing_container", "running", "data_shared", "data_submount"]
)
async def test_docker_unverified_node_or_active_instance_blocks_data_removal(node, reason, monkeypatch):
    await _download(node)
    other = _other_container("n1", "running")
    if reason == "wrong_id":
        node.cleanup.node_id = "n2"
    elif reason == "wrong_name":
        node.me.name = "another"
    elif reason == "wrong_label":
        node.me.labels.clear()
    elif reason == "missing_container":
        monkeypatch.setattr(docker_cleanup, "self_container_id", lambda _: None)
    elif reason == "running":
        node.cli.containers.list.return_value.append(other)
    elif reason == "data_shared":
        other.attrs["Mounts"] = [dict(node.me.attrs["Mounts"][1])]
        node.cli.containers.list.return_value.append(other)
    elif reason == "data_submount":
        with node.mountinfo.open("a") as stream:
            stream.write(f"3 4 0:1 /other {node.data}/nested rw - ext4 /dev/root rw\n")
    report = await docker_cleanup.cleanup_docker_downloads(node.cleanup)
    assert report.warnings and not report.models_removed and not report.images_removed
    assert (node.root / "example/model.safetensors").is_file()
    node.cli.images.remove.assert_not_called()
    other.remove.assert_not_called()


async def test_docker_stopped_inference_container_is_released_without_force(node):
    await _download(node)
    stopped = _other_container("n1")
    node.cli.containers.list.side_effect = [[node.me, stopped], [node.me]]
    report = await docker_cleanup.cleanup_docker_downloads(node.cleanup)
    stopped.remove.assert_called_once_with(force=False)
    assert not report.warnings and report.images_removed == report.models_removed == 1
