"""vLLM-Omni 适配器的文生图能力（独立 ``vllm-omni`` 引擎）。

文生图镜像为 ``vllm/vllm-omni``，由 catalog 的类别维解析（``categories`` 含 ``image``）。
本文件锁定：类别/操作/入口/启动参数，以及按 pipeline 架构收窄的图生图面。
"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import OPENAI_CHAT, OPENAI_IMAGES_EDITS, OPENAI_IMAGES_GENERATIONS, OPENAI_RESPONSES
from llmpod.core.exceptions import LLMPodValidationError


def _image_instance(tp: int = 1, port: int = 8000, model_path: str = "/models/qwen-image", served: str = "qwen-image"):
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
        task="render",  # = VLLMOmniAdapter.task_for("image")
    )


def _image_args(*, engine_version: str | None = "0.34.0", **kw) -> list[str]:
    inst = _image_instance(**kw)
    return get_adapter("vllm-omni").generate_start_args(
        inst, Topology(tp=kw.get("tp", 1)), {}, engine_version=engine_version
    )


class TestCapabilities:
    def test_image_category_declared(self):
        a = get_adapter("vllm-omni")
        assert ModelType.IMAGE in a.supported_categories
        a.validate_category(ModelType.IMAGE)  # 不抛

    def test_image_operations_by_architecture(self):
        """图像端点按模型架构派生承接面：只有具备图像条件输入的 pipeline 才承诺编辑。

        架构未知（历史数据/未探测）保守只给生成，避免把 edits 请求路由到必然 400 的上游。
        """
        a = get_adapter("vllm-omni")
        assert a.faces_for("openai", ModelType.IMAGE) == [OPENAI_IMAGES_GENERATIONS]
        # TI2I 架构（diffusers _class_name 形态，与 Model.architecture 存的一致）：生成 + 编辑
        assert a.faces_for("openai", ModelType.IMAGE, architecture="Flux2KleinPipeline") == [
            OPENAI_IMAGES_GENERATIONS,
            OPENAI_IMAGES_EDITS,
        ]
        assert a.faces_for("openai", ModelType.IMAGE, architecture="Flux3ImagePipeline") == [
            OPENAI_IMAGES_GENERATIONS,
            OPENAI_IMAGES_EDITS,
        ]
        # 非 TI2I 架构（外部文档只标文生图）：只给生成
        assert a.faces_for("openai", ModelType.IMAGE, architecture="QwenImagePipeline") == [OPENAI_IMAGES_GENERATIONS]
        # chat 面归 vllm 引擎
        assert get_adapter("vllm").faces_for("openai", ModelType.LLM) == [OPENAI_CHAT, OPENAI_RESPONSES]

    def test_image_task_vocabulary(self):
        a = get_adapter("vllm-omni")
        assert a.task_for(ModelType.IMAGE) == "render"
        assert a.category_for_task("render") == ModelType.IMAGE

    def test_image_openai_only(self):
        a = get_adapter("vllm-omni")
        assert a.protocols_for(ModelType.IMAGE) == ["openai"]

    def test_image_tp_only_no_pp(self):
        a = get_adapter("vllm-omni")
        assert a.supported_parallel_at("0.34.0", model_type=ModelType.IMAGE) == ["tp"]

    def test_image_no_multinode(self):
        a = get_adapter("vllm-omni")
        assert a.supports_multinode_for(ModelType.IMAGE) is False

    def test_cpu_offload_suggestion_is_image_only(self):
        from llmpod.apps.manager.deployment.topology import _engine_summary

        flag = "--enable-cpu-offload"
        image = _engine_summary("vllm-omni", ModelType.IMAGE)
        (suggestion,) = [p for p in image.param_suggestions if p["name"] == flag]
        assert suggestion["hint"] and not suggestion["default"] and not suggestion["choices"]
        assert flag not in image.protected_flags
        tts = _engine_summary("vllm-omni", ModelType.TTS)
        assert flag not in {p["name"] for p in tts.param_suggestions}


class TestEntrypoint:
    def test_image_entrypoint_is_vllm_serve(self):
        """omni 镜像无默认 entrypoint，必须显式 vllm serve。"""
        a = get_adapter("vllm-omni")
        assert a.entrypoint_at("0.34.0", model_type=ModelType.IMAGE) == ["vllm", "serve"]
        # chat 仍沿用镜像自带入口
        assert get_adapter("vllm").entrypoint_at("0.34.0", model_type=ModelType.LLM) is None


class TestImageStartArgs:
    def test_required_flags(self):
        args = _image_args()
        assert args[0] == "--model" and "/models/qwen-image" in args
        assert "--served-model-name" in args and "qwen-image" in args
        assert "--host" in args and "0.0.0.0" in args
        assert "--port" in args and "8000" in args
        assert "--omni" in args

    def test_no_chat_only_flags(self):
        """图像分支不注入 chat 侧 flag（否则 omni 会 argparse 崩或语义错）。"""
        args = _image_args()
        for flag in (
            "--enable-prompt-tokens-details",
            "--max-model-len",
            "--enable-auto-tool-choice",
            "--tool-call-parser",
            "--reasoning-parser",
            "--gpu-memory-utilization",
        ):
            assert flag not in args, flag

    def test_tp_injects_tensor_parallel_size(self):
        args = _image_args(tp=2)
        assert "--tensor-parallel-size" in args and "2" in args

    def test_never_adds_max_num_seqs_or_compilation_config(self):
        """assemble_args 不再给图像补 chat 专属的 CUDA graph / 并发上限。"""
        inst = _image_instance()
        args = get_adapter("vllm-omni").assemble_args(inst, Topology(tp=1), None, {})
        assert "--max-num-seqs" not in args
        assert "--compilation-config" not in args

    def test_user_extra_args_merged(self):
        """用户 extra_args 照常追加（如 --vae-use-tiling），--omni 是 protected 不被顶替。"""
        inst = _image_instance()
        args = get_adapter("vllm-omni").assemble_args(
            inst, Topology(tp=1), None, {"extra_args": ["--vae-use-tiling", "--omni"]}
        )
        assert "--vae-use-tiling" in args
        assert args.count("--omni") == 1  # 用户重复声明 --omni 被 protected 去重

    def test_cpu_offload_is_opt_in(self):
        flag = "--enable-cpu-offload"
        assert flag not in _image_args()
        args = get_adapter("vllm-omni").assemble_args(_image_instance(), Topology(tp=1), None, {"extra_args": [flag]})
        assert args.count(flag) == 1


class TestImageRejections:
    def test_pp_gt1_rejected(self):
        inst = _image_instance()
        inst.pp = 2
        with pytest.raises(LLMPodValidationError):
            get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1, pp=2), {}, engine_version="0.34.0")

    def test_multinode_rejected(self):
        inst = _image_instance()
        inst.nnodes = 2
        with pytest.raises(LLMPodValidationError):
            get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1, nnodes=2), {}, engine_version="0.34.0")

    def test_cann_rejected(self):
        inst = _image_instance()
        inst.gpu_arch = "cann"
        with pytest.raises(LLMPodValidationError):
            get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1), {}, engine_version="0.34.0")
