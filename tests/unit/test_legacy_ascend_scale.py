"""旧昇腾扩缩容时，区分原挂载、实际占卡与旧镜像。"""

from unittest.mock import AsyncMock

import pytest

from llmpod.apps.manager.deployment import scale
from llmpod.apps.manager.deployment.schemas import DeploymentConfig, GpuCandidate
from llmpod.models.deployment_gpu_assignment import DeploymentGpuAssignment
from llmpod.models.instance import Instance
from llmpod.models.model_deployment import ModelDeployment
from llmpod.models.node import Node
from tests.unit._minidb import MiniDB


def _shard(*, node="docker", model="Ascend910", image="registry/old:v1", arch="cann"):
    return Instance(
        instance_id="i",
        assigned_node=node,
        spec={
            "gpu_arch": arch,
            "assigned_gpu_uuids": ["B"],
            "ascend_chip_uuids": ["A-chip1"],
            "legacy_ascend": True,
            "resolved_image": image,
            "target_gpu_model": model,
        },
    )


def _card(uuid, physical, *, node="docker", arch="cann"):
    return GpuCandidate(
        node_id=node,
        uuid=uuid,
        ascend_phy_id=physical,
        index=0,
        total_vram_gb=64,
        name="Ascend910_9362",
        arch=arch,
        status="online",
    )


@pytest.mark.parametrize("uuid", ["A-chip1", "B"])
@pytest.mark.parametrize("owner", ["i", None])
def test_releases_only_current_assignment_even_after_rollback(uuid, owner):
    assignment = DeploymentGpuAssignment(gpu_uuid=uuid, instance_id=owner)
    assert scale._assigned_uuids([_shard()], [assignment]) == {uuid}


def test_never_releases_another_shards_card_when_assignment_is_missing():
    other = DeploymentGpuAssignment(gpu_uuid="A-chip1", instance_id="other")
    assert scale._assigned_uuids([_shard()], [other]) == {"B"}


def test_legacy_image_preference_and_ambiguity():
    card = _card("C", 5)
    rows = [_shard(), _shard(arch="nvidia", image="cuda")]
    assert scale._inherited_image(card, rows) == "registry/old:v1"
    rows.append(_shard(node="other", model=card.name, image="same-chip"))
    assert scale._inherited_image(card, rows) == "same-chip"
    rows.append(_shard(model=card.name, image="local"))
    assert scale._inherited_image(card, rows) == "local"
    rows.append(_shard(model=card.name, image="ambiguous"))
    assert scale._inherited_image(card, rows) is None


async def test_legacy_pool_excludes_board_and_chip_and_preserves_non_ascend_candidates(monkeypatch):
    db = MiniDB()
    dep = ModelDeployment(deployment_id="d", engine="vllm", legacy_ascend=True)
    db.preload(
        Node(id="docker", capabilities=["docker"]),
        Node(id="native", capabilities=["udocker"]),
        DeploymentGpuAssignment(deployment_id="d", gpu_uuid="A-chip1", instance_id="i"),
    )
    nvidia = _card("NV", None, node="native", arch="nvidia")
    cards = [
        _card("A-chip0", 0),
        _card("A-chip1", 1),
        _card("B-chip0", 2),
        _card("C-chip0", 9),
        _card("C-chip1", 8),
        _card("D-chip0", 0, node="native"),
        nvidia,
    ]
    monkeypatch.setattr(scale.deployment_service, "load_online_gpus", AsyncMock(return_value=cards))
    config = DeploymentConfig(image_tag="retired-version")
    adapter = scale.get_adapter("vllm")
    pool, occupied, archs, images = await scale._scale_candidates(
        db, dep, [_shard()], None, adapter, config, config.topology, "llm"
    )
    assert [(g.uuid, g.index) for g in pool] == [("C-chip1", 8), ("NV", 0)]
    assert pool[1] is nvidia
    assert occupied == {"A-chip1", "B"}
    assert archs == ["cann"]
    assert images == {"C-chip1": "registry/old:v1"}

    config = DeploymentConfig(image="cuda-image")
    _, _, archs, _ = await scale._scale_candidates(
        db, dep, [_shard(arch="nvidia")], None, adapter, config, config.topology, "llm"
    )
    assert archs == ["nvidia"]
