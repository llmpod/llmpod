"""在线注销的授权范围与本机数据保护。"""

from unittest.mock import AsyncMock, Mock

import pytest

from llmpod.apps.node import native_retire, native_upgrade
from llmpod.apps.node.deployers.udocker import UDockerDeployer
from llmpod.apps.node.native_launcher import Installation
from llmpod.apps.node.ops import model_cleanup
from llmpod.config.settings import settings
from llmpod.core.node_cleanup import NodeCleanup


@pytest.fixture
def installation(tmp_path, monkeypatch):
    install = Installation(tmp_path)
    deployer = UDockerDeployer(repo_dir=tmp_path / "udocker")
    models = tmp_path / "models"
    models.mkdir()
    mountinfo = tmp_path / "mountinfo"
    mountinfo.touch()
    monkeypatch.setattr(native_retire, "_MOUNTINFO", mountinfo)
    monkeypatch.setattr(native_upgrade, "check_idle", Mock())
    monkeypatch.setattr(settings, "model_store_dir", str(models))
    monkeypatch.setattr(model_cleanup, "remove_downloaded_models", Mock(return_value=(1, 0)))
    monkeypatch.setattr(deployer, "remove_downloaded_images", AsyncMock(return_value=(2, 1)))
    return install, deployer


@pytest.mark.parametrize("models,images", [(False, False), (True, False), (False, True), (True, True)])
async def test_only_explicitly_selected_downloads_are_cleaned(installation, models, images):
    install, deployer = installation
    cleanup = NodeCleanup(node_id="n1", model_dirs={7: "/store/m"} if models else None, images=images)
    report = await native_retire.cleanup_downloads(install, deployer, cleanup)
    assert model_cleanup.remove_downloaded_models.call_count == int(models)
    assert deployer.remove_downloaded_images.await_count == int(images)
    assert report.models_removed == int(models)
    assert (report.images_removed, report.images_retained) == ((2, 1) if images else (0, 0))
    assert not report.warnings


@pytest.mark.parametrize("reason", ["manual", "creating", "unknown", "busy"])
async def test_busy_repo_blocks_data_removal(installation, reason):
    install, deployer = installation
    if reason == "manual":
        (deployer.repo / "containers/manual").mkdir(parents=True)
    elif reason == "creating":
        (deployer.tmp_dir / "create-work").mkdir()
    elif reason == "unknown":
        native_retire._MOUNTINFO.unlink()
    else:
        native_upgrade.check_idle.side_effect = RuntimeError("busy")
    cleanup = NodeCleanup(node_id="n1", model_dirs={7: "/store/m"}, images=True)
    report = await native_retire.cleanup_downloads(install, deployer, cleanup)
    assert len(report.warnings) == 2
    model_cleanup.remove_downloaded_models.assert_not_called()
    deployer.remove_downloaded_images.assert_not_awaited()


@pytest.mark.parametrize("reason", ["external", "bind", "link", "failure"])
async def test_model_cleanup_skip_does_not_cancel_image_cleanup(installation, monkeypatch, reason):
    install, deployer = installation
    models = install.home / "models"
    if reason == "external":
        monkeypatch.setattr(settings, "model_store_dir", str(install.home / "external"))
    elif reason == "link":
        models.rename(install.home / "other")
        models.symlink_to("other")
    elif reason == "bind":
        native_retire._MOUNTINFO.write_text(f"1 2 0:1 /root {models}/a\\040b rw - ext4 /dev/root rw\n")
    else:
        model_cleanup.remove_downloaded_models.side_effect = PermissionError()
    cleanup = NodeCleanup(node_id="n1", model_dirs={7: "/store/m"}, images=True)
    report = await native_retire.cleanup_downloads(install, deployer, cleanup)
    assert len(report.warnings) == 1 and "模型" in report.warnings[0]
    assert not report.models_removed and report.images_removed == 2
    assert model_cleanup.remove_downloaded_models.call_count == int(reason == "failure")


async def test_external_image_repo_is_never_cleaned(installation, monkeypatch):
    install, _ = installation
    deployer = UDockerDeployer(repo_dir=install.home / "external")
    monkeypatch.setattr(deployer, "remove_downloaded_images", AsyncMock())
    report = await native_retire.cleanup_downloads(install, deployer, NodeCleanup(node_id="n1", images=True))
    assert len(report.warnings) == 1 and "镜像" in report.warnings[0]
    deployer.remove_downloaded_images.assert_not_awaited()
