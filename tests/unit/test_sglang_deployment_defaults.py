"""SGLang 新建部署的默认参数从创建记录到实际容器的回归测试。"""

import pytest

from llmpod.apps.manager.deployment.edit import DeploymentEdit, edited_config
from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.orchestrator import build_run_spec
from llmpod.apps.manager.deployment.schemas import DeploymentConfig, InstanceSpec
from llmpod.models.model import Model
from llmpod.apps.manager.deployment.deployment_service import create_deployment
from tests.unit._fakes import FakeSession

_HEALTH = "SGLANG_ENABLE_HEALTH_ENDPOINT_GENERATION"
_CACHE = "--enable-cache-report"


def _instance(model: Model) -> InstanceSpec:
    return InstanceSpec(
        instance_id="i1",
        assigned_node="n1",
        assigned_gpus=[0],
        gpu_arch="nvidia",
        target_gpu_model="NVIDIA A100",
        target_driver_version="595.84",
        model_path="/models/demo",
        port=8000,
        task=get_adapter("sglang").task_for(model.model_type),
    )


async def _create(model_type="llm", **options):
    db = FakeSession()
    model = Model(id=1, name="demo", model_type=model_type, size_gb=1.0, format="safetensors")
    db.preload(model)
    dep = await create_deployment(
        db, cluster_id=1, name="demo", model_id=1, engine="sglang", spec=DeploymentConfig(**options)
    )
    return dep, model


@pytest.mark.parametrize("model_type", ["llm", "multimodal"])
async def test_new_generation_deployment_keeps_defaults_after_edit(model_type):
    dep, model = await _create(model_type)
    inst = _instance(model)
    first = build_run_spec(dep, model, inst)
    assert first.args.count(_CACHE) == 1
    assert first.env[_HEALTH] == "0"

    dep.spec = edited_config(dep, model, DeploymentEdit(version=0, max_model_len=8192)).model_dump()
    edited = build_run_spec(dep, model, inst)
    assert edited.args.count(_CACHE) == 1
    assert edited.env[_HEALTH] == "0"


async def test_auto_selection_checks_each_instance_image():
    dep, model = await _create()
    inst = _instance(model)
    turing = inst.model_copy(update={"target_gpu_model": "NVIDIA GeForce RTX 2080 Ti"})
    legacy = build_run_spec(dep, model, turing)
    current = build_run_spec(dep, model, inst)
    assert legacy.image == "lmsysorg/sglang:v0.4.10-cu126"
    assert _CACHE in legacy.args and _HEALTH not in legacy.env
    assert _CACHE in current.args and current.env[_HEALTH] == "0"


@pytest.mark.parametrize(
    ("options", "cache", "light_health"),
    [
        ({"image_tag": "0.3.0"}, False, False),
        ({"image": "lmsysorg/sglang:v0.4.10-cu126", "image_tag": "1.0.0"}, True, False),
        ({"image_tag": "0.5.6.post2"}, True, True),
        ({"image": "private/sglang:latest"}, False, False),
        ({"image": "private/sglang:custom", "image_tag": "9.9.9"}, False, False),
        ({"command": "python3 -m sglang.launch_server --model-path {model_path} --port {port}"}, False, False),
    ],
)
async def test_defaults_follow_resolved_image_and_command(options, cache, light_health):
    dep, model = await _create(**options)
    run = build_run_spec(dep, model, _instance(model))
    assert (_CACHE in run.args) is cache
    assert run.env.get(_HEALTH) == ("0" if light_health else None)


@pytest.mark.parametrize("model_type", ["embedding", "rerank", "image", "stt"])
async def test_non_generation_tasks_keep_their_original_arguments(model_type):
    dep, model = await _create(model_type)
    run = build_run_spec(dep, model, _instance(model))
    assert _CACHE not in run.args
    assert _HEALTH not in run.env


async def test_respect_explicit_flags_and_environment():
    dep, model = await _create(engine_params={"extra_args": [_CACHE], "env": {_HEALTH: "1"}})
    run = build_run_spec(dep, model, _instance(model))
    assert run.args.count(_CACHE) == 1
    assert run.env[_HEALTH] == "1"


@pytest.mark.parametrize("args", [["--watchdog-timeout=0"], ["--watchdog-timeout", "0"], ["--config", "server.yaml"]])
async def test_keep_generation_probe_without_positive_watchdog_timeout(args):
    dep, model = await _create(engine_params={"extra_args": args})
    run = build_run_spec(dep, model, _instance(model))
    assert _CACHE in run.args
    assert _HEALTH not in run.env
