"""build_run_spec 适配器默认值接线单测（vLLM 默认值不再硬编码在编排器）。

验证编排器从适配器读 container 默认值（network/ipc/shm/restart/port/protocol/capabilities），
而非硬编码 vLLM 的 host/16g/...——加第 2 引擎只需覆盖这些 class attr，不被 vLLM 影子覆盖。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from llmpod.apps.manager.deployment.engine.base import EngineAdapter
from llmpod.apps.manager.deployment import orchestrator as orch_mod
from llmpod.apps.manager.deployment.schemas import InstanceSpec
from tests.unit.test_mindie_adapter import _conf_from_script


class _FakeAdapter(EngineAdapter):
    """非 vLLM 的假引擎：声明一套不同于 vLLM 的容器默认值。"""

    supported_categories = ["llm"]
    supported_gpu_archs = ["nvidia"]
    supported_features = ["pd"]
    supported_protocols = ["openai"]
    entrypoint = ["fake-serve"]
    command_prefix = ["fake-serve"]
    # 故意与 vLLM 不同，验证编排器用适配器的值
    default_port = 9000
    default_network_mode = "bridge"
    default_ipc = None  # None → spec 不含该字段
    default_shm_size = "8g"
    default_restart_policy = "unless-stopped"
    default_protocol = "openai"

    def generate_start_args(self, instance, topology, engine_params, *, engine_version=None):
        return ["--serve"]

    @classmethod
    def build_device_config(cls, instance, gpu_arch):
        from llmpod.apps.manager.deployment.schemas import DeviceConfig

        return DeviceConfig(runtime=None, gpus=[0], driver_mounts=[], privileged=False, cap_add=[])

    @classmethod
    def build_env(cls, instance, topology, engine_config, health_timeout_s=600):
        return {}


class TestBuildRunSpecAdapterDefaults:
    def test_spec_uses_adapter_defaults_not_vllm(self, monkeypatch):
        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: _FakeAdapter())
        dep = SimpleNamespace(
            deployment_id="dep-x", engine="fake", spec={"topology": {"tp": 1}, "image": "fake/engine:latest"}
        )
        model = SimpleNamespace()
        inst = InstanceSpec(
            instance_id="i1", assigned_node="n1", assigned_gpus=[0], model_path="/data/m", role="full", port=9000
        )

        spec = orch_mod.build_run_spec(dep, model, inst)

        # 适配器声明的默认值生效（非 vLLM 的 host/16g/no）
        assert spec.network_mode == "bridge"
        assert spec.shm_size == "8g"
        assert spec.restart_policy == "unless-stopped"
        assert spec.entrypoint == ["fake-serve"]
        # None 的字段不进 spec（default_ipc=None → 不设置，不泄漏 vLLM 的 host）
        assert spec.ipc is None
        # 设备配置来自适配器 build_device_config
        assert spec.gpus == [0]

    def test_vllm_defaults_unchanged(self):
        # 回归：VLLMAdapter 仍声明 host/ipc=host/16g/no/8000
        from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter

        a = VLLMAdapter()
        assert a.default_port == 8000
        assert a.default_network_mode == "host"
        assert a.default_ipc == "host"
        assert a.default_shm_size == "16g"
        assert a.default_restart_policy == "no"
        assert a.default_protocol == "openai"

    def test_base_defaults_neutral(self):
        # 基类默认值中性，不暗带 vLLM 值（防泄漏的根本）
        assert EngineAdapter.default_port == 0
        assert EngineAdapter.default_network_mode is None
        assert EngineAdapter.default_ipc is None
        assert EngineAdapter.default_protocol is None


class TestRocmDeploySpec:
    """AMD 部署规格端到端：真 VLLMAdapter + 真 rocm 设备配置工厂，上下文只走到 DeploySpec。"""

    def test_rocm_spec_carries_devices_and_visibility(self, monkeypatch):
        from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter

        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: VLLMAdapter())
        dep = SimpleNamespace(
            deployment_id="dep-amd", engine="vllm", spec={"topology": {"tp": 1}, "image": "rocm/vllm:placeholder"}
        )
        inst = InstanceSpec(
            instance_id="i1",
            assigned_node="n1",
            assigned_gpus=[0],
            assigned_gpu_uuids=["ca66273358907e59"],
            gpu_arch="rocm",
            render_nodes=["/dev/dri/renderD129"],
            model_path="/data/m",
            served_model_name="m",
        )

        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), inst)

        assert spec.privileged is True
        assert "/dev/dri/renderD129:/dev/dri/renderD129:rwm" in (spec.extra_devices or [])
        assert "/dev/kfd:/dev/kfd:rwm" in (spec.extra_devices or [])
        assert "HIP_VISIBLE_DEVICES" not in (spec.env or {})

    def test_rocm_without_render_nodes_blocks_spec(self, monkeypatch):
        """缺渲染节点 → 规格构建期就拒绝（fail-closed，不产出半成品规格）。"""
        from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter
        from llmpod.core.exceptions import LLMPodValidationError

        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: VLLMAdapter())
        dep = SimpleNamespace(
            deployment_id="dep-amd", engine="vllm", spec={"topology": {"tp": 1}, "image": "rocm/vllm:placeholder"}
        )
        inst = InstanceSpec(
            instance_id="i1",
            assigned_node="n1",
            assigned_gpus=[0],
            gpu_arch="rocm",
            model_path="/data/m",
            served_model_name="m",
        )

        with pytest.raises(LLMPodValidationError, match="渲染节点"):
            orch_mod.build_run_spec(dep, SimpleNamespace(), inst)


class TestCommandOverride:
    """完整启动命令：命令接管后不再拼系统参数；以默认入口开头时保留镜像入口。"""

    def _dep(self, command: str):
        return SimpleNamespace(
            deployment_id="dep-x",
            engine="fake",
            spec={"topology": {"tp": 1}, "image": "fake/engine:latest", "command": command},
        )

    def _inst(self) -> InstanceSpec:
        return InstanceSpec(instance_id="i1", assigned_node="n1", assigned_gpus=[0], model_path="/data/m", port=9000)

    def test_custom_binary_replaces_entrypoint(self, monkeypatch):
        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: _FakeAdapter())
        spec = orch_mod.build_run_spec(self._dep("myrun {model_path} --port {port}"), SimpleNamespace(), self._inst())
        assert spec.entrypoint == ["myrun", "/data/m", "--port", "9000"]
        assert spec.args == []

    def test_default_prefix_keeps_image_entrypoint(self, monkeypatch):
        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: _FakeAdapter())
        spec = orch_mod.build_run_spec(self._dep("fake-serve --port {port}"), SimpleNamespace(), self._inst())
        assert spec.entrypoint == ["fake-serve"]
        assert spec.args == ["--port", "9000"]

    def test_shell_command_runs_through_bash(self, monkeypatch):
        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: _FakeAdapter())
        spec = orch_mod.build_run_spec(
            self._dep("fake-serve --port {port} | tee /tmp/x"), SimpleNamespace(), self._inst()
        )
        assert spec.entrypoint is not None
        assert spec.entrypoint[:2] == ["/bin/bash", "-c"]
        assert spec.args == []

    def test_no_command_keeps_generated_args(self, monkeypatch):
        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: _FakeAdapter())
        dep = SimpleNamespace(
            deployment_id="dep-x", engine="fake", spec={"topology": {"tp": 1}, "image": "fake/engine:latest"}
        )
        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), self._inst())
        assert spec.entrypoint == ["fake-serve"]
        assert spec.args == ["--serve"]


class TestPlatformGeneratedCommandIgnored:
    """固化进 spec.command 的平台模板必须被忽略——否则版本感知生成被绕开。

    真实事故：MindIE 2.3.1 部署里冻结了一份旧代码按 3.x 结构生成的 config 模板
    （``truncation: 0``），走命令分支后 daemon 报「truncation should be bool」起不来。
    """

    def _dep(self, command: str, **spec_extra):
        spec = {
            "topology": {"tp": 1},
            "image": "quay.io/ascend/mindie:2.3.1-300I-Duo-py311-openeuler24.03-lts",
            "image_tag": "2.3.1",
            "command": command,
        }
        spec.update(spec_extra)
        return SimpleNamespace(deployment_id="dep-x", engine="mindie", spec=spec)

    def _inst(self) -> InstanceSpec:
        return InstanceSpec(
            instance_id="i1",
            assigned_node="n1",
            assigned_gpus=[0],
            model_path="/data/m",
            port=1025,
            tp=1,
            gpu_arch="cann",
        )

    def _stale_3x_template(self) -> str:
        """上一轮平台为 3.x 生成的模板形态（旧代码产物，config 用 3.x 结构）。"""
        from llmpod.apps.manager.deployment.engine.mindie import _ASCENDNPU_IR_ENV
        from llmpod.apps.manager.deployment.schemas import Topology

        adapter = orch_mod.get_adapter("mindie")
        inst = self._inst()
        args = adapter.generate_start_args(inst, Topology(), {}, engine_version="3.1.0")
        return adapter.command_template(args, inst).replace(_ASCENDNPU_IR_ENV + "\n", "")

    def test_edited_mindie_template_is_preserved(self):
        template = self._stale_3x_template().replace('"maxBatchSize": 200', '"maxBatchSize": 16')
        dep = self._dep(template, image=None, image_tag="3.1.0")
        inst = self._inst()
        inst.target_gpu_model = "310P3"
        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), inst)
        assert _conf_from_script(spec.args[0])["BackendConfig"]["ScheduleConfig"]["maxBatchSize"] == 16

    def test_explicit_mindie_image_selects_its_own_config(self):
        inst = self._inst()
        inst.target_gpu_model = "Ascend 310P3"
        inst.target_driver_version = "25.2.3"
        dep = self._dep(None, image_tag=None)
        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), inst)
        assert spec.entrypoint == ["/bin/bash", "-c"]
        assert _conf_from_script(spec.args[0])["BackendConfig"]["ModelDeployConfig"]["truncation"] is False
        assert "--cxx_abi=1" not in spec.args[0]

    def test_stale_platform_template_is_regenerated(self):
        """2.3.1：冻结的 3.x 模板被忽略 → 按当前代码生成 2.x 结构（truncation 为 bool）。"""
        dep = self._dep(self._stale_3x_template())
        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), self._inst())
        script = spec.args[0]
        conf = _conf_from_script(script)
        model_deploy = conf["BackendConfig"]["ModelDeployConfig"]
        assert model_deploy["truncation"] is False
        assert "layerwiseDisaggregated" not in conf["ServerConfig"]

    def test_31x_keeps_numeric_truncation(self):
        """3.1.0：同样走自动生成，结构仍为 3.x（truncation 为数字 0）。"""
        dep = self._dep(
            self._stale_3x_template(),
            image="swr.cn-south-1.myhuaweicloud.com/ascendhub/mindie:3.1.0-cann9.0.1-torch_npu2.9.0.post4-310p-openeuler24.03_lts-py3.11",
            image_tag="3.1.0",
        )
        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), self._inst())
        conf = _conf_from_script(spec.args[0])
        assert conf["BackendConfig"]["ModelDeployConfig"]["truncation"] == 0
        assert not isinstance(conf["BackendConfig"]["ModelDeployConfig"]["truncation"], bool)

    def test_handwritten_command_still_wins(self, monkeypatch):
        """用户手写的 daemon 命令（无平台脚本指纹）照旧原样执行。"""
        monkeypatch.setattr(orch_mod, "get_adapter", lambda engine: _FakeAdapter())
        dep = SimpleNamespace(
            deployment_id="dep-x",
            engine="fake",
            spec={
                "topology": {"tp": 1},
                "image": "fake/engine:latest",
                "command": "fake-serve --port {port}",
            },
        )
        spec = orch_mod.build_run_spec(dep, SimpleNamespace(), self._inst())
        assert spec.entrypoint == ["fake-serve"]
        assert spec.args == ["--port", "1025"]


class TestModelVolumes:
    """模型卷口径：单文件权重挂所在目录（配套件 mmproj/分片随目录进容器）。"""

    def test_dir_mounts_itself(self):
        assert orch_mod.model_volumes("/data/models/m-abc") == {"/data/models/m-abc": "/data/models/m-abc"}

    def test_file_mounts_parent_dir(self):
        assert orch_mod.model_volumes("/data/models/m-abc/model.gguf") == {"/data/models/m-abc": "/data/models/m-abc"}

    def test_none(self):
        assert orch_mod.model_volumes(None) is None

    def test_mmproj_outside_model_dir_is_also_mounted(self):
        """``source_subpath`` 收窄主模型到子目录、投影器在仓库根：两个目录都要挂，
        否则容器里打不开投影器（--mmproj 指向未挂载路径）。

        主模型目录已覆盖投影器时只保留父挂载点（不产生嵌套的冗余卷）。
        """
        assert orch_mod.model_volumes("/data/models/repo/Q4_K_M/model.gguf", "/data/models/repo/mmproj-F16.gguf") == {
            "/data/models/repo": "/data/models/repo"
        }
        assert orch_mod.model_volumes("/data/models/repo/model.gguf", "/data/models/other/mmproj-F16.gguf") == {
            "/data/models/repo": "/data/models/repo",
            "/data/models/other": "/data/models/other",
        }

    def test_mmproj_alone_mounts_its_dir(self):
        assert orch_mod.model_volumes(None, "/data/models/repo/mmproj-F16.gguf") == {
            "/data/models/repo": "/data/models/repo"
        }


def test_omni_voice_volume_survives_restart_and_isolates_replicas():
    from llmpod.apps.node.deployers.docker import DockerDeployer

    dep = SimpleNamespace(deployment_id="dep-a", engine="vllm-omni", spec={})

    def build(instance_id, model_type="tts"):
        inst = InstanceSpec(
            instance_id=instance_id,
            assigned_node="node-a",
            assigned_gpus=[0],
            gpu_arch="nvidia",
            model_path="/data/model",
            task="speech" if model_type == "tts" else "render",
        )
        return orch_mod.build_run_spec(dep, SimpleNamespace(model_type=model_type), inst)

    first = build("a")
    assert first.volumes == build("a").volumes
    dest = first.env["SPEAKER_SAMPLES_DIR"]
    (name,) = [k for k, v in first.volumes.items() if v == dest]
    assert not name.startswith("/")
    assert DockerDeployer._build_volumes(first.volumes, None)[name] == {"bind": dest, "mode": "rw"}
    assert name not in build("b").volumes
    assert build("a", "image").volumes == {"/data/model": "/data/model"}
    assert "SPEAKER_SAMPLES_DIR" not in build("a", "image").env


def test_custom_command_preserves_version_when_selecting_entrypoint():
    class VersionedAdapter(_FakeAdapter):
        def entrypoint_at(self, engine_version, *, model_type=None):
            return ["serve-legacy"] if engine_version == "1.0" else ["serve-current"]

    entrypoint, args = VersionedAdapter().command_run_argv("fake-serve --serve", "nvidia", engine_version="1.0")
    assert entrypoint == ["serve-legacy"]
    assert args == ["--serve"]


@pytest.mark.parametrize(
    ("engine", "tag", "image_part"),
    [
        ("mindie", "3.1.0", "post4-a3-openeuler"),
        ("mindie", "3.0.0", "3.0.0-800I-A3"),
        ("vllm", "0.23.0", "v0.23.0rc1-a3"),
        ("vllm", "0.30.0", "v0.30.0-a3-openeuler"),
        ("vllm", "0.35.0", "v0.35.0rc1-a3-openeuler"),
    ],
)
def test_a3_udocker_spec(tmp_path, engine, tag, image_part):
    from llmpod.apps.node.deployers.udocker import UDockerDeployer

    dep = SimpleNamespace(deployment_id="dep-a3", engine=engine, spec={"image_tag": tag})
    inst = InstanceSpec(
        instance_id="i1",
        assigned_node="lab",
        assigned_gpus=[1],
        model_path="/model",
        gpu_arch="cann",
        target_gpu_model="Ascend910_9362",
        target_driver_version="25.5.5",
    )
    spec = orch_mod.build_run_spec(dep, SimpleNamespace(), inst)
    assert image_part in spec.image and "310p" not in spec.image
    assert spec.gpus is None and spec.runtime == "ascend"
    # 未上报物理号的旧节点沿用索引，udocker 在节点上另行映射可见设备。
    assert spec.env["ASCEND_VISIBLE_DEVICES"] == "1"
    if engine == "mindie":
        assert spec.env["ASCEND_RT_VISIBLE_DEVICES"] == "1"
    assert UDockerDeployer(repo_dir=tmp_path, exec_mode="P1")._validate_spec(spec) == [1]
    if engine == "mindie":
        assert "torch_dtype" not in spec.args[0]
        assert "container_execmode" in spec.args[0]
        adapter = orch_mod.get_adapter(engine)
        assert adapter.is_platform_generated_command(adapter.command_template(spec.args, inst))


@pytest.mark.parametrize("engine", ["mindie", "vllm"])
async def test_ascend_docker_maps_chips_and_rechecks_before_create(engine, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from llmpod.apps.node.deployers import ascend, docker
    from llmpod.apps.node.exceptions import TaskExecutionError
    from llmpod.apps.manager.deployment.schemas import DeploymentConfig, GpuCandidate
    from llmpod.config.ascend import ascend_devices

    cards = [
        GpuCandidate(
            uuid=f"board-chip{i}",
            node_id="lab",
            index=i,
            ascend_phy_id=8 + i,
            arch="cann",
            name="Ascend910_9362",
            driver_version="25.5.5",
            total_vram_gb=64,
            status="online",
        )
        for i in range(2)
    ]
    monkeypatch.setattr(orch_mod.deployment_service, "allocate_unique_port", AsyncMock(return_value=8000))
    inst = InstanceSpec(
        instance_id="i1",
        assigned_node="lab",
        assigned_gpus=[1, 0],
        tp=2,
        assigned_gpu_uuids=["board-chip1", "board-chip0"],
    )
    model = SimpleNamespace(model_type="llm", name="m", architecture=None, source="huggingface", mmproj_file=None)
    config = DeploymentConfig(topology={"tp": 2})
    await orch_mod._stamp_assigned_instances(
        None,
        [inst],
        adapter=orch_mod.get_adapter(engine),
        model=model,
        config=config,
        gpu_pool=cards,
        arch="cann",
        util=0.9,
        local_taken={},
    )
    dep = SimpleNamespace(deployment_id="dep", engine=engine, spec=config.model_dump())
    spec = orch_mod.build_run_spec(dep, model, inst)
    assert spec.extra_devices == ascend_devices([9, 8])
    assert ascend.assigned_uuids(spec) == inst.assigned_gpu_uuids
    monkeypatch.setattr(ascend.AscendCollector, "collect", lambda self: cards)
    monkeypatch.setattr(docker, "get_docker_client", Mock())
    deployer = docker.DockerDeployer()
    create = Mock()
    monkeypatch.setattr(deployer, "_create_or_replace", create)
    await deployer.deploy(spec)
    kwargs = create.call_args.args[1]
    assert kwargs["devices"] == ascend_devices([9, 8])
    assert kwargs["environment"]["ASCEND_VISIBLE_DEVICES"] == "9,8"
    assert "ASCEND_RT_VISIBLE_DEVICES" not in kwargs["environment"]
    override = spec.model_copy(update={"env": {**spec.env, "ASCEND_VISIBLE_DEVICES": "1,0"}})
    with pytest.raises(TaskExecutionError, match="ASCEND_VISIBLE_DEVICES"):
        await deployer.deploy(override)
    cards[0].ascend_phy_id = 7
    with pytest.raises(TaskExecutionError, match="UUID"):
        await deployer.deploy(spec)
    assert create.call_count == 1


def test_ascend_label_legacy_and_invalid_identity():
    from llmpod.apps.node.deployers.ascend import assigned_uuids
    from llmpod.apps.node.exceptions import TaskExecutionError
    from llmpod.tunnel.schemas import DeploySpec
    from llmpod.utils.docker_naming import LABEL_ASCEND_UUIDS

    spec = DeploySpec(name="legacy", image="test", runtime="ascend")
    assert assigned_uuids(spec) is None
    for raw in ("invalid", "null", "[]", '[""]', '["a","a"]', "[1]"):
        spec.labels = {LABEL_ASCEND_UUIDS: raw}
        with pytest.raises(TaskExecutionError, match="UUID"):
            assigned_uuids(spec)
