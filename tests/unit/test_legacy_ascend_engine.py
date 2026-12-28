"""旧昇腾部署的镜像、命令、设备可见性按 26.12.18 语义保留。"""

from types import SimpleNamespace

import pytest

from llmpod.apps.manager.deployment import image_catalog
from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.orchestrator import build_run_spec
from llmpod.apps.manager.deployment.reconciler import resolve_image
from llmpod.apps.manager.deployment.schemas import DeploymentConfig, InstanceSpec
from llmpod.core.exceptions import LLMPodValidationError
from tests.unit.test_mindie_adapter import _conf_from_script


def _old_instance(model, image=None):
    return InstanceSpec(
        legacy_ascend=True,
        instance_id="old",
        assigned_node="n",
        gpu_arch="cann",
        target_gpu_model=model,
        target_driver_version="26.0",
        assigned_gpu_uuids=["board-b", "board-a"],
        assigned_gpus=[1, 0],
        resolved_image=image,
        model_path="/data/model",
        served_model_name="q",
        port=8300,
        tp=2,
    )


@pytest.mark.parametrize(
    "engine,model,tag,expected",
    [
        ("vllm", "310P3", None, "vllm-ascend-310p-0300"),
        ("vllm", "910B4", None, "vllm-ascend-910b"),
        ("vllm", "Ascend910C", None, "vllm-ascend-910c"),
        ("vllm", "Ascend950", None, "vllm-ascend-950dt"),
        ("mindie", "310P3", None, "mindie-ascend-310p"),
        ("mindie", "310P3", "3.0.0", "mindie-ascend-310p-0300"),
        ("mindie", "310P3", "2.3.1", "mindie-ascend-310p-0231"),
        ("mindie", None, None, "mindie-ascend-310p"),
    ],
)
def test_legacy_instance_without_image_falls_back_to_old_catalog(engine, model, tag, expected):
    inst = _old_instance(model)
    ref, entry = image_catalog.resolve_instance_image(
        engine, get_adapter(engine), DeploymentConfig(image_tag=tag), inst, model_type="llm"
    )
    assert entry.id == expected and ref == entry.image


def test_new_ascend_deployments_ignore_previous_image_and_match_new_hardware():
    inst = _old_instance("Ascend910C", "private/old:1")
    inst.legacy_ascend = False
    ref = resolve_image("vllm", get_adapter("vllm"), DeploymentConfig(), inst)
    assert ref == "quay.io/ascend/vllm-ascend:v0.30.0-a3-openeuler"
    inst.target_gpu_model = None
    with pytest.raises(LLMPodValidationError):
        resolve_image("vllm", get_adapter("vllm"), DeploymentConfig(), inst)


def test_legacy_pull_and_start_keep_old_vllm_variant_and_user_settings():
    ref = "quay.io/ascend/vllm-ascend:v0.30.0-310p-openeuler"
    inst = _old_instance("Ascend910C", ref)
    config = DeploymentConfig(
        image="other/image:latest",
        engine_params={"extra_args": ["--max-num-seqs", "9"], "env": {"MY_FLAG": "custom"}},
    )
    dep = SimpleNamespace(engine="vllm", deployment_id="dep")
    assert resolve_image("vllm", get_adapter("vllm"), config, inst) == ref
    run = build_run_spec(dep, SimpleNamespace(model_type="llm"), inst, config=config)
    assert run.image == ref
    assert "--enforce-eager" in run.args
    assert run.args[run.args.index("--max-num-seqs") + 1] == "9"
    assert run.env["MY_FLAG"] == "custom"
    assert run.env["ASCEND_VISIBLE_DEVICES"] == "1,0"
    assert "ASCEND_RT_VISIBLE_DEVICES" not in run.env
    assert run.extra_devices[:2] == ["/dev/davinci1:/dev/davinci1:rwm", "/dev/davinci0:/dev/davinci0:rwm"]


def test_legacy_mindie_version_controls_config_and_template_with_dynamic_ports():
    ref = "quay.io/ascend/mindie:2.3.1-300I-Duo-py311-openeuler24.03-lts"
    inst = _old_instance("Ascend910_9362", ref)
    dep = SimpleNamespace(engine="mindie", deployment_id="dep")
    config = DeploymentConfig(image_tag="3.1.0")
    assert resolve_image("mindie", get_adapter("mindie"), config, inst) == ref
    run = build_run_spec(dep, SimpleNamespace(model_type="llm"), inst, config=config)
    assert run.image == ref
    assert run.entrypoint == ["/bin/bash", "-c"]
    assert run.env["ASCEND_VISIBLE_DEVICES"] == run.env["ASCEND_RT_VISIBLE_DEVICES"] == "1,0"
    script = run.args[0]
    assert '"torch_dtype": "float16"' in script
    assert "container_execmode" not in script
    conf = _conf_from_script(script)
    assert conf["BackendConfig"]["ModelDeployConfig"]["truncation"] is False
    assert conf["BackendConfig"]["npuDeviceIds"] == [[0, 1]]
    assert conf["ServerConfig"]["port"] == 8300
    assert conf["ServerConfig"]["metricsPort"] == 8302


@pytest.mark.parametrize("saved_image", [None, "private/mindie:custom"])
def test_legacy_private_image_keeps_custom_command_and_version(saved_image):
    inst = _old_instance("Ascend910", saved_image)
    dep = SimpleNamespace(engine="mindie", deployment_id="dep")
    config = DeploymentConfig(image="private/mindie:configured", image_tag="3.1.0", command="start --port {port}")
    run = build_run_spec(dep, SimpleNamespace(model_type="llm"), inst, config=config)
    assert run.image == (saved_image or config.image)
    assert run.entrypoint[0] == "/usr/local/bin/docker-entrypoint.sh"
    assert run.args == ["start --port 8300", "bash"]


def test_image_added_to_new_catalog_does_not_change_existing_custom_entrypoint():
    # 12.18 中 A3 自带镜像未声明版本时，直接用 bash 入口。
    ref = "swr.cn-south-1.myhuaweicloud.com/ascendhub/mindie:3.1.0-cann9.0.1-torch_npu2.9.0.post4-a3-openeuler24.03_lts-py3.11"
    inst = _old_instance("Ascend910C", ref)
    dep = SimpleNamespace(engine="mindie", deployment_id="dep")
    run = build_run_spec(dep, SimpleNamespace(model_type="llm"), inst, config=DeploymentConfig(image=ref))
    assert run.image == ref
    assert run.entrypoint == ["/bin/bash", "-c"]
