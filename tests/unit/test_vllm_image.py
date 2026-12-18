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
        """图像端点按模型架构派生操作声明：只有具备图像条件输入的 pipeline 才声明编辑。

        架构未知（历史数据/未探测）只声明生成；网关不按 operations 拦截请求，编辑能力由上游响应决定。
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

    def test_image_parallel_vocabulary_tp_pp(self):
        a = get_adapter("vllm-omni")
        assert a.supported_parallel_at("0.34.0", model_type=ModelType.IMAGE) == ["tp", "pp"]

    def test_image_multinode_supported(self):
        a = get_adapter("vllm-omni")
        assert a.supports_multinode_for(ModelType.IMAGE) is True
        assert a.supports_multinode_at("0.34.0", model_type=ModelType.IMAGE) is True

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
    def test_pp_injects_pipeline_parallel_size(self):
        inst = _image_instance()
        inst.pp = 2
        args = get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1, pp=2), {}, engine_version="0.34.0")
        assert "--pipeline-parallel-size" in args and "2" in args
        assert "--omni" in args

    def test_pp_validated_for_image(self):
        """图像 pp>1 通过并行校验（引擎级豁免非解码器类别拒绝）。"""
        get_adapter("vllm-omni").validate_parallel(Topology(tp=1, pp=2), model_type=ModelType.IMAGE)

    def test_multinode_head_and_worker(self):
        """nnodes>1：head(rank0) 无 --headless，worker(rank>0) 带 --headless，保留 --omni。"""
        a = get_adapter("vllm-omni")
        head = _image_instance()
        head.nnodes = 2
        head.master_addr = "10.0.0.1"
        head.master_port = 29501
        head_args = a.generate_start_args(head, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        assert "--nnodes" in head_args and "2" in head_args
        assert "--node-rank" in head_args and "0" in head_args
        assert "--master-addr" in head_args and "10.0.0.1" in head_args
        assert "--master-port" in head_args and "29501" in head_args
        assert "--headless" not in head_args
        assert "--omni" in head_args

        worker = _image_instance()
        worker.nnodes = 2
        worker.node_rank = 1
        worker.master_addr = "10.0.0.1"
        worker.master_port = 29501
        worker_args = a.generate_start_args(worker, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        assert "--node-rank" in worker_args and "1" in worker_args
        assert "--headless" in worker_args
        assert "--omni" in worker_args

    def test_multinode_structure_expand_accepts(self):
        """拓扑展开（编排路径）带 model_type 接受图像多机。"""
        insts = get_adapter("vllm-omni").expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.IMAGE)
        assert len(insts) == 2

    def test_multinode_division_rule(self):
        """pp 参与跨机分摊：tp×pp 整除 nnodes（tp=1,pp=2,nnodes=2 合法；tp×pp 分不开即拒）。"""
        a = get_adapter("vllm-omni")
        assert len(a.expand_topology(Topology(tp=1, pp=2, nnodes=2), model_type=ModelType.IMAGE)) == 2
        for topology in (Topology(tp=2, nnodes=3), Topology(tp=2, pp=2, nnodes=3)):
            with pytest.raises(LLMPodValidationError):
                a.expand_topology(topology, model_type=ModelType.IMAGE)

    def test_multinode_all_catalog_versions(self):
        """catalog 收录的 vllm-omni 版本一视同仁允许多机（版本词表缺省放行）。"""
        from llmpod.apps.manager.deployment import image_catalog

        a = get_adapter("vllm-omni")
        versions = [
            e.engine_version
            for e in image_catalog.list_entries(
                engine="vllm-omni",
                arch="nvidia",
                gpu_model="NVIDIA H100-SXM-80GB",
                driver_version="595.84",
                model_type=ModelType.IMAGE,
            )
        ]
        assert versions
        for version in versions:
            assert a.supports_multinode_at(version, model_type=ModelType.IMAGE) is True, version

    def test_pp_architecture_rejection_not_exempted(self):
        """类别豁免只跳过类别级拒绝：架构级拒绝（无跨层通道的架构）仍然生效。"""
        with pytest.raises(LLMPodValidationError, match="架构"):
            get_adapter("vllm-omni").validate_parallel(
                Topology(tp=1, pp=2),
                architecture="Qwen2ForSequenceClassification",
                model_type=ModelType.IMAGE,
            )

    def test_multinode_command_template_has_headless(self):
        """多机完整命令模板带 {headless} 占位（worker 渲染为 --headless）。"""
        from llmpod.apps.manager.deployment.command import render_command_template

        a = get_adapter("vllm-omni")
        inst = _image_instance()
        inst.nnodes = 2
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.generate_start_args(inst, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        template = a.command_template(args, inst)
        assert "{headless}" in template
        inst.node_rank = 1
        assert "--headless" in render_command_template(template, inst, a)

    def test_cann_rejected(self):
        inst = _image_instance()
        inst.gpu_arch = "cann"
        with pytest.raises(LLMPodValidationError):
            get_adapter("vllm-omni").generate_start_args(inst, Topology(tp=1), {}, engine_version="0.34.0")
