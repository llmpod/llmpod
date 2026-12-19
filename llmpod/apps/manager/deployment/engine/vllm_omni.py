"""vLLM-Omni 引擎适配器（文生图 / 语音合成）。

与 ``vllm`` 适配器独立注册：镜像不同（``vllm/vllm-omni``）、入口相同但必须显式给
``vllm serve --omni``、启动参数不注入任何 chat 侧 flag，支持单机/多机 nvidia 的
tp / pp 并行。能力声明按类别由本适配器承载，``vllm`` 不再声明这些类别。
"""

from __future__ import annotations

from llmpod.apps.manager.deployment.engine.base import ParamSuggestion, fill_absent_args
from llmpod.apps.manager.deployment.engine.vllm_base import VLLMBaseAdapter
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
    ModelType.TTS: "语音合成",
}


class VLLMOmniAdapter(VLLMBaseAdapter):
    """vLLM-Omni 适配器（文生图 / 语音合成）。"""

    supported_formats = ["safetensors"]
    supported_protocols = ["openai"]
    default_protocol = "openai"
    supported_gpu_archs = ["nvidia"]
    supported_categories = [ModelType.IMAGE, ModelType.TTS]
    supported_operations = [
        OPENAI_IMAGES_GENERATIONS,
        OPENAI_IMAGES_EDITS,  # 图生图；按 pipeline 架构收窄，见 faces_for
        OPENAI_AUDIO_SPEECH,
    ]
    supported_parallel = ["tp", "pp"]
    supports_multinode = True

    type_to_task = {
        ModelType.IMAGE: "render",
        ModelType.TTS: "speech",
    }

    # omni 镜像无默认 ENTRYPOINT，必须显式 vllm serve
    entrypoint = list(VLLMBaseAdapter.command_prefix)
    trust_remote_code_flag = "--trust-remote-code"
    memory_utilization_flag = "--gpu-memory-utilization"
    memory_reservation_hint = (
        "vLLM-Omni 的显存占比仅用于调度预留。请按模型阶段在 --deploy-config 或 "
        "--stage-overrides 中配置显存预算，平台不会自动覆盖各阶段的配置。"
    )
    protected_flags = [
        "--model",
        "--served-model-name",
        "--host",
        "--port",
        "--tensor-parallel-size",
        "--pipeline-parallel-size",
        "--nnodes",
        "--node-rank",
        "--master-addr",
        "--master-port",
        "--headless",
        "--omni",
    ]
    command_json_value_flags = {"--stage-overrides"}
    param_suggestions = [
        ParamSuggestion(name="--deploy-config", hint="镜像内的多阶段部署 YAML 路径"),
        ParamSuggestion(name="--stage-overrides", hint="按阶段覆盖配置，值为 JSON 对象"),
        ParamSuggestion(name="--task-type", hint="模型支持的启动任务类型，如 VoiceDesign"),
    ]

    def param_suggestions_for(self, model_type: str | None) -> list[ParamSuggestion]:
        if model_type != ModelType.IMAGE:
            return self.param_suggestions
        return [
            *self.param_suggestions,
            ParamSuggestion(
                name="--enable-cpu-offload", hint="将暂时不用的模型组件卸载到系统内存，节省显存，可能降低推理速度"
            ),
        ]

    # 支持图生图（TI2I）的 vLLM-Omni pipeline 架构，按 diffusers ``_class_name`` 的 casefold
    # 形态存放（与 ``Model.architecture`` 存的值同形态，见
    # apps/manager/model_source/inference.py:infer_architecture）。
    #
    # 与 SGLang 那份清单**刻意各自独立**：两者证据来源不同（SGLang 逐 release 核过
    # pipeline_config 的 task 声明；这里是 vLLM-Omni 发布说明与外部文档对 FLUX Klein 系
    # 标注的「文生图/编辑」能力），不能互相担保。未收录的架构按「仅文生图」声明——
    # 编辑能力留给管理端探测或上游 400 反馈，网关不按 operations 拦截请求。
    # **均未真机实测。**
    _TI2I_ARCHITECTURES = frozenset(
        {
            "flux2kleinpipeline",
            "flux2kleinbasepipeline",
            "flux3imagepipeline",
        }
    )

    # 媒体管线非解码器，但 omni 已声明 pp：对图像/语音豁免模型级类别拒绝
    pp_exempt_categories = frozenset(supported_categories)

    @classmethod
    def faces_for(
        cls,
        family: str,
        model_type: str,
        engine_version: str | None = None,
        architecture: str | None = None,
        *,
        model_ref: str | None = None,
    ) -> list[str]:
        """图像端点是否承诺编辑面，取决于 pipeline 是否具备图像条件输入。

        vLLM-Omni 的 ``/v1/images/edits`` 对所有模型都挂着，但对纯文生图模型回 400，
        因此按类别声明前用 ``architecture``（diffusers ``_class_name``）区分：命中 TI2I
        白名单才声明编辑能力，架构未知按「仅生成」声明。网关按协议族选路，不据此拦截请求。
        """
        faces = super().faces_for(family, model_type, engine_version, architecture, model_ref=model_ref)
        if model_type == ModelType.IMAGE and not (architecture and architecture.casefold() in cls._TI2I_ARCHITECTURES):
            faces = [face for face in faces if face != OPENAI_IMAGES_EDITS]
        return faces

    def configure_storage(
        self, instance: InstanceSpec, deployment_id: str, env: dict[str, str], volumes: dict[str, str]
    ) -> None:
        if self.category_for_task(instance.task) != ModelType.TTS:
            return
        # 命名卷随实例重启复用。不同副本不共享音色，网关按原注册端点选路。
        path = env.setdefault("SPEAKER_SAMPLES_DIR", "/var/lib/llmpod/speakers")
        if not path.startswith("/") or path == "/" or path in volumes.values():
            raise LLMPodValidationError("SPEAKER_SAMPLES_DIR 须为独立的容器内绝对目录")
        volumes[f"llmpod-speakers-{deployment_id}-{instance.instance_id}"] = path

    def generate_start_args(
        self,
        instance: InstanceSpec,
        topology: Topology,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        """NVIDIA 单机/多机部署。模型专属的多阶段参数由用户和镜像提供。"""
        category = self.category_for_task(instance.task)
        label = _CATEGORY_LABELS.get(category, "媒体推理")
        if (instance.gpu_arch or "nvidia") not in self.supported_gpu_archs:
            raise LLMPodValidationError(
                f"vLLM-Omni {label}首期仅支持 nvidia 架构（当前 {instance.gpu_arch}）；cann/rocm 的 omni 构建未验证"
            )
        self.validate_instance_parallel(instance, category, engine_version, label=f"vLLM-Omni {label}")
        args = self._serve_base_args(instance)
        if instance.tp > 1 or not topology.is_homogeneous:
            args += ["--tensor-parallel-size", str(instance.tp)]
        args.append("--omni")
        args += self._pp_args(instance)
        args += self._multinode_args(instance, engine_version, model_type=category)
        return fill_absent_args(args, list(engine_params.get("extra_args") or []))
