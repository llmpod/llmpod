"""vLLM-Omni 引擎适配器（文生图 / 文生音）。

与 ``vllm`` 适配器独立注册：镜像不同（``vllm/vllm-omni``）、入口相同但必须显式给
``vllm serve --omni``、启动参数不注入任何 chat 侧 flag，且首期仅支持单机 nvidia 的
tp 并行。能力声明按类别由本适配器承载，``vllm`` 不再声明这些类别。
"""

from __future__ import annotations

from llmpod.apps.manager.deployment.engine.base import fill_absent_args
from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import (
    OPENAI_IMAGES_EDITS,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_AUDIO_SPEECH,
)
from llmpod.core.exceptions import LLMPodValidationError

_CATEGORY_LABELS = {
    ModelType.IMAGE: "文生图",
    ModelType.TTS: "文生音",
}


class VLLMOmniAdapter(VLLMAdapter):
    """vLLM-Omni 适配器（文生图 / 文生音）。"""

    supported_gpu_archs = ["nvidia"]
    supported_categories = [ModelType.IMAGE, ModelType.TTS]
    supported_operations = [
        OPENAI_IMAGES_GENERATIONS,
        OPENAI_IMAGES_EDITS,  # 图生图；按 pipeline 架构收窄，见 faces_for
        OPENAI_AUDIO_SPEECH,
    ]
    supported_parallel = ["tp"]
    supports_multinode = False

    type_to_task = {
        ModelType.IMAGE: "render",
        ModelType.TTS: "speech",
    }

    # omni 镜像无默认 ENTRYPOINT，必须显式 vllm serve
    entrypoint = VLLMAdapter.command_prefix
    # 不补 chat 的 --max-num-seqs / --compilation-config
    _injects_chat_defaults = False

    # 系统必控 flag：用户 extra_args 同名不覆盖（防把 omni 部署改成 chat 语义）
    protected_flags = VLLMAdapter.protected_flags + ["--omni"]

    # 支持图生图（TI2I）的 vLLM-Omni pipeline 架构，按 diffusers ``_class_name`` 的 casefold
    # 形态存放（与 ``Model.architecture`` 存的值同形态，见
    # apps/manager/model_source/inference.py:infer_architecture）。
    #
    # 与 SGLang 那份清单**刻意各自独立**：两者证据来源不同（SGLang 逐 release 核过
    # pipeline_config 的 task 声明；这里是 vLLM-Omni 发布说明与外部文档对 FLUX Klein 系
    # 标注的「文生图/编辑」能力），不能互相担保。未收录的架构一律按「仅文生图」保守处理——
    # 上游对不支持 image conditioning 的模型回 400，不该由网关把请求路由过去。
    # **均未真机实测。**
    _TI2I_ARCHITECTURES = frozenset(
        {
            "flux2kleinpipeline",
            "flux2kleinbasepipeline",
            "flux3imagepipeline",
        }
    )

    @classmethod
    def faces_for(
        cls,
        family: str,
        model_type: str,
        engine_version: str | None = None,
        architecture: str | None = None,
    ) -> list[str]:
        """图像端点是否承诺编辑面，取决于 pipeline 是否具备图像条件输入。

        vLLM-Omni 的 ``/v1/images/edits`` 对所有模型都挂着，但对纯文生图模型回 400——
        按类别一刀切声明两个面会把必然失败的请求路由过去。故以 ``architecture``
        （diffusers ``_class_name``）区分：命中 TI2I 白名单才保留编辑面，架构未知同样
        按最保守的「仅生成」处理。
        """
        faces = super().faces_for(family, model_type, engine_version, architecture)
        if model_type == ModelType.IMAGE and not (
            architecture and architecture.casefold() in cls._TI2I_ARCHITECTURES
        ):
            faces = [face for face in faces if face != OPENAI_IMAGES_EDITS]
        return faces

    def generate_start_args(
        self,
        instance: InstanceSpec,
        topology: Topology,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        """omni 类类别共用的启动参数：``vllm serve <path> --omni``。

        **不注入任何 chat 侧 flag**——``--omni`` 走的是 omni 特有的推理管线（DiT /
        talker+code2wav），解析器、context-length、prompt-tokens-details、tool-calling
        都不适用，传给 omni 会 argparse 崩或语义错。

        **模型专属参数不由网关注入**：文生图的 ``--deploy-config`` 与文生音的
        ``--deploy-config`` / ``--stage-overrides`` / ``--task-type`` 按模型而变
        （Qwen3-TTS 要 stage-overrides，Fish Speech 不用），网关没有可靠的模型→参数映射表，
        由用户在 extra_args 里显式给，传错由上游启动报错暴露。同理不注入 ``--max-model-len``：
        omni 的 context 预算含 prompt + codec token，硬传会压缩可生成的音频时长。

        版本可用性不在此层判定——由 catalog 的类别专属条目决定（有该版本的 omni 条目
        即可部署，如 0.32.0/0.34.0）。首期只验证单机 nvidia CUDA13（驱动 ≥580）链路，
        非 nvidia、pp>1、nnodes>1 在组装期硬拒。
        """
        label = _CATEGORY_LABELS.get(self.category_for_task(instance.task), "媒体推理")
        if (instance.gpu_arch or "nvidia") not in self.supported_gpu_archs:
            raise LLMPodValidationError(
                f"vLLM-Omni {label}首期仅支持 nvidia 架构（当前 {instance.gpu_arch}）；"
                "cann/rocm 的 omni 构建未验证"
            )
        if max(1, int(instance.pp)) > 1:
            raise LLMPodValidationError(f"vLLM-Omni {label}不支持流水线并行（pp={instance.pp}）；请设 pp=1")
        if instance.nnodes and instance.nnodes > 1:
            raise LLMPodValidationError(
                f"vLLM-Omni {label}不支持平台的多机部署参数（nnodes={instance.nnodes}）；请设 nnodes=1"
            )
        args = self._serve_base_args(instance) + ["--omni"]
        return fill_absent_args(args, list(engine_params.get("extra_args") or []))
