"""vLLM-Omni 适配器的文生音（TTS）能力：与文生图共用 vLLM-Omni 独立镜像与 ``--omni`` 入口。

TTS 不在 vLLM 主仓库，只在独立 vLLM-Omni（``vllm serve <model> --omni``）。
本文件锁定：类别放行、操作声明、启动参数只注入 ``--omni``（模型专属的 deploy-config /
stage-overrides 由用户 extra_args 给）、与文生图共用一道 omni 版本/架构门。
"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.core.exceptions import LLMPodValidationError
from llmpod.config.enums import ModelType
from llmpod.config.operations import OPENAI_AUDIO_SPEECH


def _tts_instance(tp: int = 1, port: int = 8000, model_path: str = "/models/qwen3-tts", served: str = "qwen-tts"):
    return InstanceSpec(
        instance_id="i1",
        engine_instance_id="e1",
        node_rank=0,
        rank=0,
        role="full",
        tp=tp,
        pp=1,
        nnodes=1,
        port=port,
        model_path=model_path,
        served_model_name=served,
        task="speech",  # = VLLMOmniAdapter.task_for("tts")
    )


def _tts_args(*, engine_version: str | None = "0.34.0", extra_args: list[str] | None = None, **kw) -> list[str]:
    inst = _tts_instance(**kw)
    params = {"extra_args": extra_args} if extra_args else {}
    return get_adapter("vllm-omni").generate_start_args(
        inst, Topology(tp=kw.get("tp", 1), max_model_len=8192), params, engine_version=engine_version
    )


class TestCapabilities:
    def test_tts_category_declared(self):
        a = get_adapter("vllm-omni")
        assert ModelType.TTS in a.supported_categories
        a.validate_category(ModelType.TTS)  # 不抛

    def test_tts_operations_speech(self):
        a = get_adapter("vllm-omni")
        assert a.faces_for("openai", ModelType.TTS) == [OPENAI_AUDIO_SPEECH]

    def test_tts_task_vocabulary(self):
        a = get_adapter("vllm-omni")
        assert a.task_for(ModelType.TTS) == "speech"
        assert a.category_for_task("speech") == ModelType.TTS

    def test_tts_recommends_vllm_omni(self):
        from llmpod.apps.manager.deployment.recommend import recommend_engine

        assert recommend_engine("tts") == "vllm-omni"

    def test_tts_parallel_vocabulary_tp_pp(self):
        a = get_adapter("vllm-omni")
        assert a.supported_parallel_at("0.34.0", model_type=ModelType.TTS) == ["tp", "pp"]

    def test_tts_multinode_supported(self):
        a = get_adapter("vllm-omni")
        assert a.supports_multinode_for(ModelType.TTS) is True
        assert a.supports_multinode_at("0.34.0", model_type=ModelType.TTS) is True

    def test_tts_entrypoint_is_vllm_serve(self):
        """omni 镜像无默认 ENTRYPOINT，须显式 vllm serve。"""
        a = get_adapter("vllm-omni")
        assert a.entrypoint_at("0.34.0", model_type=ModelType.TTS) == a.command_prefix


class TestTtsStartArgs:
    def test_required_flags(self):
        args = _tts_args()
        assert args[0] == "--model" and "/models/qwen3-tts" in args
        assert "--served-model-name" in args and "qwen-tts" in args
        assert "--host" in args and "0.0.0.0" in args
        assert "--port" in args and "8000" in args

    def test_injects_omni(self):
        assert "--omni" in _tts_args()

    def test_never_injects_task(self):
        """--task 在 vLLM 0.13 起已移除，任何版本都不该注入（TTS 走 --omni）。"""
        for ver in ("0.34.0", "0.40.0", None):
            assert "--task" not in _tts_args(engine_version=ver), ver

    def test_never_injects_max_model_len(self):
        """omni 的 context 含 prompt + codec token，硬传会压缩可生成音频时长。"""
        assert "--max-model-len" not in _tts_args()

    def test_no_chat_side_flags(self):
        args = _tts_args()
        assert "--enable-prompt-tokens-details" not in args
        assert "--tool-call-parser" not in args
        assert "--compilation-config" not in args
        assert "--max-num-seqs" not in args

    def test_model_specific_flags_come_from_extra_args(self):
        """--deploy-config / --stage-overrides 不由网关注入，原样来自用户 extra_args。"""
        extra = ["--deploy-config", "vllm_omni/deploy/qwen3_tts.yaml", "--task-type", "CustomVoice"]
        args = _tts_args(extra_args=extra)
        assert "--deploy-config" in args
        assert "vllm_omni/deploy/qwen3_tts.yaml" in args
        assert "--task-type" in args
        # 网关自己不注入（不传 extra_args 时不存在）
        assert "--deploy-config" not in _tts_args()

    def test_tp_passed_when_greater_than_one(self):
        assert "--tensor-parallel-size" in _tts_args(tp=2)
        assert "--tensor-parallel-size" not in _tts_args(tp=1)


class TestOmniGate:
    """文生音与文生图共用一道 omni 门：架构、版本、pp、多机。"""

    def test_rejects_non_nvidia(self):
        inst = _tts_instance()
        inst.gpu_arch = "cann"
        with pytest.raises(LLMPodValidationError, match="nvidia"):
            get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1), {}, engine_version="0.34.0")

    def test_old_version_not_rejected_by_gate(self):
        """版本可用性交给 catalog：omni 门不再按版本拒（0.30.0 若有专属条目即可部署）。"""
        args = _tts_args(engine_version="0.30.0")
        assert "--omni" in args

    def test_tts_pp_injects_pipeline_parallel_size(self):
        inst = _tts_instance()
        inst.pp = 2
        args = get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1, pp=2), {}, engine_version="0.34.0")
        assert "--pipeline-parallel-size" in args and "2" in args
        assert "--omni" in args

    def test_tts_pp_validated(self):
        get_adapter("vllm-omni").validate_parallel(Topology(tp=1, pp=2), model_type=ModelType.TTS)

    def test_tts_multinode_args(self):
        """文生音多机：head 无 --headless，worker 带 --headless，保留 --omni。"""
        a = get_adapter("vllm-omni")
        head = _tts_instance()
        head.nnodes = 2
        head.master_addr = "10.0.0.1"
        head.master_port = 29501
        head_args = a.generate_start_args(head, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        assert "--nnodes" in head_args and "2" in head_args
        assert "--node-rank" in head_args and "0" in head_args
        assert "--master-addr" in head_args and "10.0.0.1" in head_args
        assert "--headless" not in head_args
        assert "--omni" in head_args

        worker = _tts_instance()
        worker.nnodes = 2
        worker.node_rank = 1
        worker.master_addr = "10.0.0.1"
        worker.master_port = 29501
        worker_args = a.generate_start_args(worker, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        assert "--node-rank" in worker_args and "1" in worker_args
        assert "--headless" in worker_args
        assert "--omni" in worker_args

    def test_tts_multinode_structure_expand_accepts(self):
        insts = get_adapter("vllm-omni").expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.TTS)
        assert len(insts) == 2

    def test_tts_multinode_command_template_has_headless(self):
        from llmpod.apps.manager.deployment.command import render_command_template

        a = get_adapter("vllm-omni")
        inst = _tts_instance()
        inst.nnodes = 2
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.generate_start_args(inst, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        template = a.command_template(args, inst)
        assert "{headless}" in template
        inst.node_rank = 1
        assert "--headless" in render_command_template(template, inst, a)

    def test_unknown_version_not_gated(self):
        """版本未知不门控（缺数据不卡，与既有姿态一致）。"""
        assert "--omni" in _tts_args(engine_version=None)


class TestOmniIsolation:
    def test_registry_selects_sibling_adapters(self):
        from llmpod.apps.manager.deployment.engine import registered_engines
        from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter
        from llmpod.apps.manager.deployment.engine.vllm_base import VLLMBaseAdapter
        from llmpod.apps.manager.deployment.engine.vllm_omni import VLLMOmniAdapter

        assert type(get_adapter("vllm")) is VLLMAdapter
        assert type(get_adapter("vllm-omni")) is VLLMOmniAdapter
        assert VLLMBaseAdapter in VLLMOmniAdapter.__bases__
        assert VLLMBaseAdapter in VLLMAdapter.__bases__
        assert not issubclass(VLLMOmniAdapter, VLLMAdapter)
        assert all(type(get_adapter(name)) is not VLLMBaseAdapter for name in registered_engines())

    def test_wizard_suggestions_and_protected_flags(self):
        import llmpod.services  # noqa: F401 - 先初始化服务，避免 schemas 与 node_service 循环导入
        from llmpod.apps.manager.deployment.topology import _engine_summary

        omni = _engine_summary("vllm-omni")
        standard = _engine_summary("vllm")
        assert omni.deployable and "vllm-omni" in omni.image
        assert not omni.kv_cache_dtype_options and standard.kv_cache_dtype_options
        names = {p["name"] for p in omni.param_suggestions}
        assert {"--deploy-config", "--stage-overrides", "--task-type"} <= names
        assert names.isdisjoint({"--tool-call-parser", "--reasoning-parser", "--speculative-config"})
        assert "--stage-overrides" not in {p["name"] for p in standard.param_suggestions}
        assert names.isdisjoint(omni.protected_flags)
        assert "--omni" in omni.protected_flags and "--omni" not in standard.protected_flags
        assert "--max-model-len" not in omni.protected_flags and "--max-model-len" in standard.protected_flags

    def test_protected_flags_cover_parallel_and_multinode_args(self):
        """protected_flags 必须覆盖 generate_start_args（含基类 _pp_args/_multinode_args）硬编码的并行/多机 flag（防漂移）。"""
        from llmpod.apps.manager.deployment.engine.vllm_omni import VLLMOmniAdapter

        hardcoded = {
            "--model",
            "--served-model-name",
            "--host",
            "--port",
            "--tensor-parallel-size",
            "--omni",
            "--pipeline-parallel-size",
            "--nnodes",
            "--node-rank",
            "--master-addr",
            "--master-port",
            "--headless",
        }
        assert hardcoded <= set(VLLMOmniAdapter.protected_flags)

    def test_extra_args_cannot_override_multinode_flags(self):
        """用户 extra_args 不能覆盖系统拼装的 pp / 多机参数。"""
        a = get_adapter("vllm-omni")
        inst = _tts_instance(tp=2)
        inst.pp = 2
        inst.nnodes = 2
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.assemble_args(
            inst,
            Topology(tp=2, pp=2, nnodes=2),
            None,
            {
                "extra_args": [
                    "--pipeline-parallel-size",
                    "9",
                    "--nnodes",
                    "9",
                    "--node-rank",
                    "9",
                    "--master-addr",
                    "1.2.3.4",
                    "--master-port",
                    "1",
                    "--headless",
                ]
            },
        )
        assert args[args.index("--pipeline-parallel-size") + 1] == "2"
        assert args[args.index("--nnodes") + 1] == "2"
        assert args[args.index("--node-rank") + 1] == "0"
        assert args[args.index("--master-addr") + 1] == "10.0.0.1"
        assert args[args.index("--master-port") + 1] == "29501"
        assert args.count("--headless") == 0

    def test_omni_uses_own_command_json_flags(self):
        omni = get_adapter("vllm-omni")
        assert "--stage-overrides" not in get_adapter("vllm").command_json_value_flags
        assert "--speculative-config" not in omni.command_json_value_flags
        omni.validate_command_json_values("""vllm serve --omni --stage-overrides '{"0":{"devices":"0"}}'""")
        with pytest.raises(LLMPodValidationError, match="--stage-overrides"):
            omni.validate_command_json_values("vllm serve --omni --stage-overrides '{bad}'")

    def test_omni_merge_and_command_round_trip(self):
        from types import SimpleNamespace
        from llmpod.apps.manager.deployment.command import render_command_template, validate_command_for_topology

        omni = get_adapter("vllm-omni")
        inst = _tts_instance(tp=2, port=9123)
        topology = Topology(tp=2)
        image = SimpleNamespace(engine_version="0.34.0", params={"args": ["--max-model-len", "2048"]})
        stages = '{"0":{"devices":"0,1"}}'
        extra = ["--stage-overrides", stages, "--port", "1", "--max-model-len", "4096", "--omni"]
        args = omni.assemble_args(inst, topology, image, {"extra_args": extra})
        assert args.count("--omni") == 1 and args[args.index("--port") + 1] == "9123"
        assert args[args.index("--max-model-len") + 1] == "4096"
        assert "--max-num-seqs" not in args and "--compilation-config" not in args
        template = omni.command_template([*omni.command_prefix, *args], inst)
        validate_command_for_topology(template, topology, omni)
        rendered = render_command_template(template, inst, omni)
        assert omni.command_run_argv(rendered, "nvidia") == (["vllm", "serve"], args)

    def test_omni_device_and_environment(self):
        from llmpod.apps.manager.deployment.schemas import EngineConfig

        omni = get_adapter("vllm-omni")
        inst = _tts_instance()
        inst.assigned_gpus = [1]
        assert omni.build_device_config(inst, "nvidia").gpus == [1]
        with pytest.raises(ValueError):
            omni.build_device_config(inst, "cann")
        env = omni.build_env(inst, Topology(tp=1), EngineConfig(), health_timeout_s=4500)
        assert env["VLLM_ENGINE_READY_TIMEOUT_S"] == "4500"
        assert "ASCEND_VISIBLE_DEVICES" not in env
