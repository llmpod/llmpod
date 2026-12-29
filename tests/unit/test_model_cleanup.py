"""udocker 注销只删除由本节点下载且可核对归属的模型文件。"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from llmpod.apps.node.executors.ensure_model import EnsureModelExecutor
from llmpod.apps.node.models import LocalTask
from llmpod.apps.node.ops.model_cleanup import remove_downloaded_models
from llmpod.config.settings import settings
from llmpod.tunnel.schemas import MANIFEST_FILE_NAME

MODELS = {11: "/cluster/models/example"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "models").mkdir()
    monkeypatch.setenv("LLMPOD_HOME", str(tmp_path))
    monkeypatch.setenv("LLMPOD_NATIVE_LAUNCHER", "1")
    monkeypatch.setattr(settings, "deployer_type", "udocker")
    monkeypatch.setattr(settings, "model_store_dir", str(tmp_path / "models"))
    monkeypatch.setattr(settings, "udocker_model_root", "/cluster/models")
    return tmp_path


def _write_model(directory):
    (directory / "parts").mkdir(parents=True)
    (directory / "parts/model.safetensors").write_bytes(b"weights")
    (directory / "config.json").write_text("{}")
    (directory / MANIFEST_FILE_NAME).write_text(json.dumps({"files": ["config.json", "parts/model.safetensors"]}))


async def _ensure(source="modelscope"):
    task = LocalTask("t1", "ENSURE_MODEL", "MODEL_PLACEMENT", "model:11:n1", "n1", "PENDING")
    task.payload = {"model_id": 11, "source": source, "source_kind": "transformers_folder", "local_dir": MODELS[11]}

    async def download(payload, secrets, local_dir, report, cancel_event):
        _write_model(local_dir)

    report = AsyncMock()
    await EnsureModelExecutor(downloader=download, min_free_gb=0).execute(task, None, report, asyncio.Event())
    assert report.await_args.args[0] == "SUCCESS"


async def test_cleanup_checks_node_model_and_frozen_directory(home):
    await _ensure()
    directory = home / "models/example"
    assert remove_downloaded_models(home, "n1", {}) == (0, 0)
    assert remove_downloaded_models(home, "n2", MODELS) == (0, 1)
    assert remove_downloaded_models(home, "n1", {22: MODELS[11]}) == (0, 1)
    assert remove_downloaded_models(home, "n1", {11: str(directory)}) == (0, 1)
    assert remove_downloaded_models(home, "n1", {11: "/cluster/models/../models/example"}) == (0, 1)
    assert remove_downloaded_models(home, "n1", MODELS) == (1, 0)
    assert not directory.exists() and (home / "models").is_dir()
    assert remove_downloaded_models(home, "n1", MODELS) == (0, 0)


async def test_cleanup_protects_imported_host_aliases_and_overlaps(home):
    await _ensure()
    directory = home / "models/example"
    for alias in (str(directory), str(directory / "parts"), "/cluster/models", "/cluster/models/example/parts"):
        assert remove_downloaded_models(home, "n1", MODELS, [alias]) == (0, 1)
        assert (directory / "parts/model.safetensors").is_file()
    assert remove_downloaded_models(home, "n1", {**MODELS, 12: MODELS[11]}) == (0, 2)
    assert remove_downloaded_models(home, "n1", MODELS, ["/cluster/models/another"]) == (1, 0)


async def test_cleanup_leaves_extra_files_and_unrelated_directories(home):
    await _ensure("huggingface")
    manual = home / "models/example/parts/local.txt"
    manual.write_text("mine")
    sibling = home / "models/other"
    _write_model(sibling)
    assert remove_downloaded_models(home, "n1", MODELS) == (1, 0)
    assert manual.read_text() == "mine"
    assert not (manual.parent / "model.safetensors").exists()
    assert (sibling / "parts/model.safetensors").read_bytes() == b"weights"


async def test_interrupted_removal_is_not_reported_as_intact(home, monkeypatch):
    from llmpod.apps.node.ops import model_cleanup

    await _ensure()
    warnings = []

    def partial(directory, files):
        (directory / "config.json").unlink()
        raise PermissionError("read-only")

    monkeypatch.setattr(model_cleanup, "_remove_files", partial)
    assert remove_downloaded_models(home, "n1", MODELS, warnings=warnings) == (0, 0)
    assert len(warnings) == 1 and "部分" in warnings[0]


@pytest.mark.parametrize("source", ["node", "local", "huggingface"])
async def test_preexisting_download_manifest_does_not_prove_ownership(home, source):
    directory = home / "models/example"
    _write_model(directory)
    await _ensure(source)
    assert remove_downloaded_models(home, "n1", MODELS) == (0, 1)
    assert (directory / "parts/model.safetensors").read_bytes() == b"weights"


@pytest.mark.parametrize("change", ["file", "manifest", "record", "symlink", "directory_link", "hardlink"])
async def test_changed_model_is_retained_whole(home, change):
    await _ensure()
    directory = home / "models/example"
    weight = directory / "parts/model.safetensors"
    if change == "file":
        weight.write_bytes(b"changed")
    elif change == "manifest":
        (directory / MANIFEST_FILE_NAME).write_text(json.dumps({"files": ["../manual"]}))
    elif change == "record":
        (home / "data/downloaded-model-11.json").write_text("invalid")
    elif change == "symlink":
        weight.replace(home / "manual")
        weight.symlink_to(home / "manual")
    elif change == "directory_link":
        weight.parent.replace(home / "manual")
        weight.parent.symlink_to(home / "manual")
    else:
        (home / "manual").hardlink_to(weight)
    assert remove_downloaded_models(home, "n1", MODELS) == (0, 1)
    assert weight.exists() and (directory / "config.json").exists()


@pytest.mark.parametrize("case", ["partial", "no_data", "external", "not_native"])
async def test_unowned_directory_or_record_failure_does_not_fail_download(home, monkeypatch, case):
    if case == "partial":
        (home / "models/example").mkdir()
        (home / "models/example/notes.txt").touch()
    elif case == "no_data":
        (home / "data").rmdir()
    elif case == "external":
        monkeypatch.setattr(settings, "model_store_dir", str(home / "custom"))
    else:
        monkeypatch.delenv("LLMPOD_NATIVE_LAUNCHER")
    await _ensure()
    assert remove_downloaded_models(home, "n1", MODELS) == (0, 1)
    store = home / ("custom" if case == "external" else "models")
    assert (store / "example/parts/model.safetensors").exists()
    assert not list((home / "data").glob("*.json"))
