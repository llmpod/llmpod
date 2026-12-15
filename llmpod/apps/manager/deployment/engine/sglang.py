"""SGLang 引擎适配器。

SGLang 服务 OpenAI chat / embeddings / rerank 端点（与 vLLM 同构），但参数词汇不同：
rerank 直接是 ``--is-embedding``（cross-encoder 由 /v1/rerank 暴露），非 vLLM 的 --task classify。
镜像 ``lmsysorg/sglang`` 无 ENTRYPOINT（CMD /bin/bash），必须显式传 entrypoint。

同一个 SGLang 也服务文生图（diffusion）：镜像/引擎不变，差异只在入口与两个 flag——
LLM 走 ``python3 -m sglang.launch_server``，文生图走 CLI 子命令 ``sglang serve`` +
``--model-type diffusion --output-path ""``。故这里按 ``model_type`` 分叉入口与参数，
不再单独注册引擎。
"""

from __future__ import annotations

from llmpod.apps.manager.deployment.engine.base import (
    EngineAdapter,
    KVCacheDtypeOption,
    ParamSuggestion,
    fill_absent_args,
    hf_nccl_env,
    nvidia_device_config,
    rocm_device_config,
)
from llmpod.apps.manager.deployment.image_catalog import engine_vocab, version_key
from llmpod.apps.manager.deployment.schemas import DeviceConfig, EngineConfig, InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import (
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_IMAGES_EDITS,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_RERANK,
    OPENAI_RESPONSES,
    OPENAI_AUDIO_TRANSCRIPTIONS,
)
from llmpod.core.exceptions import LLMPodValidationError

# 支持图生图（TI2I）的 diffusion pipeline 架构。判据取自 sglang 注册表：每条
# pipeline_config 声明 ``task = ModelTaskType.T2I | TI2I | T2V | ...``，TI2I 系才会在
# /v1/images/edits 真正可用。未列出的架构一律按 T2I 保守处理。
#
# 键用 **diffusers ``_class_name`` 形态**（``*Pipeline``，无 ``Config`` 后缀）：这是
# ``Model.architecture`` 对 diffusers 仓库存的值（见 model_source/inference.py:infer_architecture
# 原样返回 ``model_index["_class_name"]``）。sglang 内部对应的配置类名多一个 ``Config`` 后缀
# （如 ``QwenImage21PipelineConfig``），此处**不要**写成那个形态——生产数据不是它。
#
# 下方两条表均以 casefold 形态存放（``qwenimage21pipeline`` 即 ``QwenImage21Pipeline``），
# 查表前统一 ``.casefold()``，架构名大小写不敏感。
# 键统一 casefold 后存放（查表口径大小写不敏感，见 _is_ti2i_architecture）。
_TI2I_ARCHITECTURES = frozenset(
    {
        "qwenimage21pipeline",
        "flux2pipeline",
        "flux2kleinpipeline",
        "flux2kleinbasepipeline",
        "flux3imagepipeline",
        "hunyuanimage3pipeline",
    }
)

# 架构（diffusers ``_class_name``）→ SGLang ``--model-id`` 短名。
#
# 为什么需要这张表：平台把远程源模型目录 slugify 成路径安全名（点号变横杠，见
# placement.py:slugify_name），而 SGLang diffusion 识别模型是靠**路径字符串**匹配注册表
# （``"qwen-image-2.1" in hf_id``）。名字一变就匹配失败 → 回退 diffusers 通用后端 →
# 组件精度配置不全 → 启动崩溃。显式给 ``--model-id`` 让 sglang 按注册短名选配置，
# 与目录名怎么变无关——和 vLLM 读 config.json architectures 是同一思路。
#
# 只收录**验证过**的条目；查不到就不补，退回自动探测（不因收录缺口把部署搞挂）。
#   - QwenImage21Pipeline / StableDiffusion3Pipeline：真机实测通过。
#   - QwenImagePipeline：取自 sglang 注册表 _MODEL_HF_PATH_TO_NAME（Qwen/Qwen-Image），未真机验证。
# 注意 SD3.5-turbo 也走 StableDiffusion3Pipeline：注册表无 turbo 变体，借同架构基础 id 即可
# ——pipeline 配置只决定跑哪些 stage / 如何加载组件，权重仍从 ``--model-path`` 读。
_IMAGE_MODEL_ID_BY_ARCHITECTURE = {
    "qwenimage21pipeline": "qwen-image-2.1",
    "qwenimagepipeline": "qwen-image",
    "stablediffusion3pipeline": "stable-diffusion-3.5-large",
}


def _is_ti2i_architecture(architecture: str) -> bool:
    """模型架构是否支持图生图（TI2I）。大小写不敏感，兼容不同来源的写法。"""
    return architecture.casefold() in _TI2I_ARCHITECTURES


class SGLangAdapter(EngineAdapter):
    """SGLang 适配器（nvidia / rocm）。"""

    supported_formats = ["safetensors"]
    supported_gpu_archs = ["nvidia", "rocm"]
    supported_categories = [
        ModelType.LLM,
        ModelType.MULTIMODAL,
        ModelType.EMBEDDING,
        ModelType.RERANK,
        ModelType.IMAGE,  # 文生图（diffusion，走 --model-type diffusion）
        ModelType.STT,  # 语音识别（主库 /v1/audio/transcriptions，llm 后端；无 TTS）
    ]
    supported_operations = [
        OPENAI_CHAT,
        OPENAI_RESPONSES,
        OPENAI_EMBEDDINGS,
        OPENAI_RERANK,
        OPENAI_IMAGES_GENERATIONS,
        OPENAI_IMAGES_EDITS,
        OPENAI_AUDIO_TRANSCRIPTIONS,
    ]
    supported_parallel = ["tp", "pp"]  # ep 未测不声明
    supports_multinode = True  # --nnodes/--node-rank/--dist-init-addr（词表按版本再判）
    # rocm 的 pp>1 与多机都不支持（判据与文案由基类统一出，与 vLLM 同口径）
    single_node_arch_labels = {"rocm": "AMD(rocm)"}
    trust_remote_code_flag = "--trust-remote-code"
    supported_features = []
    deployable = True
    # SGLang task 词汇（引擎自己的词，与 vLLM 不同：rerank 就是 rerank，非 classify）
    type_to_task = {
        ModelType.LLM: "generate",
        ModelType.MULTIMODAL: "generate",
        ModelType.EMBEDDING: "embed",
        ModelType.RERANK: "rerank",
        ModelType.IMAGE: "render",
        ModelType.STT: "transcription",
    }

    # 类别最低引擎版本（通用镜像条目的下限；专属条目不受约束）。见
    # ``EngineAdapter.category_engine_floors``。
    # - image ≥0.5.18：``sglang serve``(0.5.5) / ``--model-type``(0.5.10) / ``--output-path``
    #   (0.5.8.post1) / ``--served-model-name``(0.5.18) 四个 flag 齐备的最早版本，低于它
    #   拼出的命令在 argparse 崩。
    # - stt ≥0.5.10：``/v1/audio/transcriptions`` 自 0.5.10 起（0.5.9 的 tag 里没有该路由）。
    category_engine_floors = {ModelType.IMAGE: "0.5.18", ModelType.STT: "0.5.10"}

    # 文生图所需 flag 集合的最早 SGLang 版本（逐 release tag 核过源码）：
    # ``sglang serve`` 子命令 v0.5.5（cli/main.py）、``--model-type`` v0.5.10
    # （cli/serve.py 的 _extract_model_type_override）、``--output-path`` v0.5.8.post1
    # （multimodal_gen/runtime/server_args.py）、``--served-model-name`` v0.5.18
    # （runtime/server_args/server_args.py，此前只有 --model-id）。四个都要，故取最大值。
    # 低于此版本的镜像拼出的命令会在 argparse 崩，而那时下载与卡租约已发生——组装期先拒。
    image_min_engine_version = category_engine_floors[ModelType.IMAGE]

    # 语音识别（``POST /v1/audio/transcriptions``）的最早 SGLang 版本。
    # v0.5.9 发版日与引入该端点的 PR #16983 合入同日，但 v0.5.9 的 tag 里没有该路由
    # （serving_transcription.py / models/whisper.py 均不存在），v0.5.10 起才有。
    # Qwen3-ASR 架构还要更晚（v0.5.11 起）；Whisper 走 v0.5.10 即可。
    stt_min_engine_version = category_engine_floors[ModelType.STT]

    # 系统必控 flag（与 generate_start_args 硬编码集一致；用户 extra_args 同名被忽略并告警）。
    # --model-type/--output-path/--num-gpus 只用于文生图分支，但列进 protected 后 LLM 侧用户
    # 传同名字样也会被忽略——三者都不是 SGLang LLM 的参数，忽略不会损失正常用法，换来图像端点
    # 不被用户覆盖成非 diffusion、不恢复落盘、世界大小不与 tp 脱钩。
    protected_flags = [
        "--model-path",
        "--served-model-name",
        "--host",
        "--port",
        "--tp-size",
        "--num-gpus",
        "--pp-size",
        "--context-length",
        "--is-embedding",
        "--nnodes",
        "--node-rank",
        "--dist-init-addr",
        "--model-type",
        "--output-path",
    ]

    # 完整启动命令回显时换成占位符的参数（部署期逐实例回填）
    command_placeholder_flags = {
        "--model-path": "{model_path}",
        "--served-model-name": "{served_model_name}",
        "--port": "{port}",
        "--tp-size": "{tp}",
        "--num-gpus": "{tp}",
        "--pp-size": "{pp}",
        "--nnodes": "{nnodes}",
        "--node-rank": "{node_rank}",
        "--dist-init-addr": "{master_addr}:{master_port}",
    }
    command_prefix = ["python3", "-m", "sglang.launch_server"]
    # 文生图走 CLI 子命令入口（``sglang serve``），与 LLM 的 launch_server 模块入口不同
    image_command_prefix = ["sglang", "serve"]
    # 推荐自由参数（均非 protected）。--mem-fraction-static 不在 protected：它是用户熟悉的显存占比
    # 取值依据，可在前端 args 预览直接改（账本预留经 memory_utilization_from 跟随其值）。
    # chip 只保证「能拼出 flag」——实际可用性由镜像 tag 的引擎版本决定（slru/priority 等为
    # 较新版本取值）；HiCache 三件套（开关 + hicache-size 或 hicache-ratio）须同时添加。
    param_suggestions = [
        ParamSuggestion(name="--dtype", hint="计算精度", choices=["auto", "half", "bfloat16", "float16"]),
        ParamSuggestion(name="--trust-remote-code", hint="信任远程代码"),
        ParamSuggestion(name="--quantization", hint="量化方案", choices=["awq", "gptq", "fp8", "marlin"]),
        ParamSuggestion(name="--attention-backend", hint="注意力后端", choices=["flashinfer", "triton", "torch_sdpa"]),
        # ---- tool calling / 推理输出解析器 ----
        # 平台已默认注入 auto（按模型自己的 chat template 检测）；这里是手动指定时用的常用值
        # （SGLang 词表与 vLLM 不同：如 deepseek-r1 带连字符、Qwen2.5 系为 qwen25）。
        ParamSuggestion(
            name="--tool-call-parser",
            hint="工具调用解析器",
            choices=[
                "qwen25",
                "qwen3_coder",
                "glm45",
                "llama3",
                "mistral",
                "kimi_k2",
                "deepseekv3",
                "pythonic",
                "hermes",
            ],
        ),
        ParamSuggestion(
            name="--reasoning-parser",
            hint="推理内容解析器",
            choices=["qwen3", "deepseek-r1", "deepseek-v3", "glm45", "kimi_k2", "mistral", "gpt-oss"],
        ),
        ParamSuggestion(
            name="--sampling-backend",
            hint="采样后端",
            choices=["flashinfer", "pytorch"],
        ),
        # ---- 前缀缓存（RadixAttention 默认开启）----
        ParamSuggestion(name="--disable-radix-cache", hint="关闭前缀缓存"),
        ParamSuggestion(
            name="--radix-eviction-policy",
            hint="radix 树淘汰策略",
            choices=["lru", "lfu", "slru", "priority"],
        ),
        ParamSuggestion(name="--page-size", hint="页大小（tokens）"),
        # ---- KV cache 量化 ----
        ParamSuggestion(
            name="--kv-cache-dtype",
            hint="KV cache 存储精度",
            choices=["auto", "fp8_e4m3", "fp8_e5m2", "bf16"],
        ),
        # ---- KV cache 卸载至主机内存（HiCache 层级缓存）----
        ParamSuggestion(name="--enable-hierarchical-cache", hint="HiCache 分级缓存开关"),
        ParamSuggestion(name="--hicache-size", hint="host 内存 KV 池大小（GB）"),
        ParamSuggestion(name="--hicache-ratio", hint="host KV 池 = GPU KV 池 × 此比例"),
        ParamSuggestion(
            name="--hicache-write-policy",
            hint="HiCache 写策略",
            choices=["write_through", "write_back", "write_through_selective"],
        ),
        ParamSuggestion(
            name="--hicache-io-backend",
            hint="GPU↔CPU KV 传输后端",
            choices=["kernel", "direct", "kernel_ascend"],
        ),
        ParamSuggestion(
            name="--hicache-mem-layout",
            hint="host 内存池布局",
            choices=["page_first", "layer_first"],
        ),
        ParamSuggestion(name="--hicache-storage-backend", hint="L3 持久存储后端"),
    ]

    # KV cache 精度支持矩阵：前端 Step2 高级参数下拉 + 显存估算折算同源。
    # 首项空值 = 默认不量化（不写 flag）；fp8 系列把 KV 压到 1 字节/元素，容量约翻倍；
    # bf16 是显式指定（占用与默认同档），列出供用户固定精度。
    kv_cache_dtype_flags = ["--kv-cache-dtype"]
    kv_cache_dtype_options = [
        KVCacheDtypeOption(value="", label="默认(不量化)", hint="KV 按模型原始精度存储"),
        KVCacheDtypeOption(
            value="fp8_e4m3",
            label="FP8 E4M3",
            dtype_bytes=1.0,
            args=["--kv-cache-dtype", "fp8_e4m3"],
            hint="KV 约减半；动态范围小、精度更高",
        ),
        KVCacheDtypeOption(
            value="fp8_e5m2",
            label="FP8 E5M2",
            dtype_bytes=1.0,
            args=["--kv-cache-dtype", "fp8_e5m2"],
            hint="KV 约减半；动态范围大、精度略低",
        ),
        KVCacheDtypeOption(
            value="bf16",
            label="BF16",
            dtype_bytes=2.0,
            args=["--kv-cache-dtype", "bf16"],
            hint="显式 BF16 存储",
        ),
    ]

    # SGLang 镜像无 ENTRYPOINT（CMD /bin/bash），必须显式传；参数不带 `sglang serve` 前缀
    entrypoint = ["python3", "-m", "sglang.launch_server"]

    # ---- 容器/服务默认值（SGLang；对齐 vLLM：host 网络 + IPC + shm 供 NCCL）----
    default_port = 8000
    default_master_port = 5001  # 多机 dist-init 端口（--dist-init-addr ip:port）
    default_network_mode = "host"
    default_ipc = "host"
    default_shm_size = "16g"
    default_restart_policy = "no"
    # SGLang http_server 自带 anthropic 兼容层（/v1/messages 与 openai 面同进程同端口，无需启动 flag）；
    # /v1/responses 同理。responses 地板 0.5.1（0.5.0 无——GitHub tag 逐版核验
    # serving_responses.py，0.5.1 起 @app.post("/v1/responses") 默认注册、init 无 flag
    # 门控；0.5.17 本地镜像工件复核，未真机实测）
    supported_protocols = ["openai", "anthropic"]
    protocol_floors = {OPENAI_RESPONSES: "0.5.1"}
    default_protocol = "openai"
    # 显存占比 flag：用户熟悉的首要依据（账本预留与注入均取它）
    memory_utilization_flag = "--mem-fraction-static"

    def entrypoint_at(self, engine_version: str | None, *, model_type: str | None = None) -> list[str] | None:
        """文生图走 CLI ``sglang serve``（--model-type 由 CLI 在进入 ServerArgs 前剥离），
        其余（含类别未知的既有调用）沿用模块入口 ``python3 -m sglang.launch_server``。"""
        if model_type == ModelType.IMAGE:
            return self.image_command_prefix
        return self.entrypoint

    def command_prefix_at(self, model_type: str | None = None) -> list[str]:
        if model_type == ModelType.IMAGE:
            return self.image_command_prefix
        return self.command_prefix

    @classmethod
    def faces_for(
        cls,
        family: str,
        model_type: str,
        engine_version: str | None = None,
        architecture: str | None = None,
    ) -> list[str]:
        """图像端点声明的面，按**模型架构的真实任务类型**派生。

        SGLang 0.5.23 的 diffusion 服务同时暴露 ``/v1/images/generations``（T2I）与
        ``/v1/images/edits``（TI2I，multipart），但**两者不是同一个能力**：T2I 纯文生图模型
        收到 edits 请求会回 400 ``input_reference is not supported for T2I models``。

        按 ``model_type=image`` 一刀切声明两个面，会让网关把 edits 请求路由到不支持它的
        端点，用户只能撞上游 400 才知道。故以 ``architecture``（diffusers ``_class_name``，
        ``Model.architecture`` 存的值）区分：

        - ``*TI2I*`` 系（如 ``QwenImage21Pipeline``）→ 生成 + 编辑
        - 其余 T2I 系（如 ``StableDiffusion3Pipeline``）→ 仅生成

        ``architecture`` 未知（历史数据/未探测）时按最保守的「仅生成」处理：新端点默认不
        承诺编辑能力，避免再次放行到必然 400 的路径。
        """
        faces = super().faces_for(family, model_type, engine_version, architecture)
        if model_type == ModelType.IMAGE and not (architecture and _is_ti2i_architecture(architecture)):
            faces = [face for face in faces if face != OPENAI_IMAGES_EDITS]
        return faces

    @classmethod
    def supports_multinode_for(cls, model_type: str | None) -> bool:
        """文生图多机未验证：fail-closed（无论版本词表）。

        语音识别（Whisper 等 encoder-decoder）多机同样未验证，一并 fail-closed。
        """
        if model_type in (ModelType.IMAGE, ModelType.STT):
            return False
        return super().supports_multinode_for(model_type)

    def supported_parallel_at(self, engine_version: str | None, *, model_type: str | None = None) -> list[str]:
        """文生图无流水线并行概念，并行词只剩 tp。

        语音识别（encoder-decoder）pp 同样无意义，只留 tp。
        """
        if model_type in (ModelType.IMAGE, ModelType.STT):
            return ["tp"]
        return super().supported_parallel_at(engine_version, model_type=model_type)

    @classmethod
    def validate_cross_node(cls, tp: int, pp: int, nnodes: int) -> None:
        """SGLang 多机分片规则（``engine.py _calculate_rank_ranges`` 的源码语义）：
        ``pp_size_per_node = max(pp//nnodes, 1)``、``nnodes_per_pp_rank = max(nnodes//pp, 1)``、
        ``tp_size_per_node = tp // nnodes_per_pp_rank``——**仅 (tp×pp) 整除 nnodes 不够**，
        分区不能有取整失真：pp 整除 nnodes（每节点多个 stage），或 nnodes 整除 pp 且 tp
        整除 nnodes/pp（一个 stage 跨多节点）。tp=2/pp=3/nnodes=2 这类「总卡数整除但
        分不开」的形状，引擎会静默按另一个每节点卡数拉起（多起进程炸 device ordinal /
        少起 stage 挂 rendezvous），调度预留与引擎实跑对不上，必须在此拒。
        """
        pp_fits_in_nodes = pp % nnodes == 0
        stage_spans_nodes = nnodes % pp == 0 and tp % (nnodes // pp) == 0
        if not (pp_fits_in_nodes or stage_spans_nodes):
            raise LLMPodValidationError(
                f"topology.tp×pp({tp}×{pp}) 须能按节点均分到 nnodes({nnodes})："
                f"pp 整除 nnodes，或 nnodes 整除 pp 且 tp 整除 nnodes/pp（SGLang 按 stage 分节点）"
            )

    @classmethod
    def build_device_config(cls, instance: InstanceSpec, gpu_arch: str) -> DeviceConfig:
        if gpu_arch == "nvidia":
            return nvidia_device_config(instance)
        if gpu_arch == "rocm":
            return rocm_device_config(instance)
        raise NotImplementedError(f"SGLang 适配器不支持该 GPU 架构: {gpu_arch}")

    @classmethod
    def build_env(
        cls,
        instance: InstanceSpec,
        topology: Topology,
        engine_config: EngineConfig,
        health_timeout_s: int = 600,
    ) -> dict:
        env = hf_nccl_env(engine_config, instance, cls.default_nccl_ifname)
        # rocm 不注入任何可见性变量（同 vLLM.build_env 的理由：vLLM/引擎侧对
        # HIP_VISIBLE_DEVICES 做 int()，收窄交给 rocm_device_config 的设备直通）
        return env

    def generate_start_args(
        self,
        instance: InstanceSpec,
        topology: Topology,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        # 并行度取实例自带值（异构副本各份形状不同，部署级 topology 只等于首份模板）
        tp = max(1, int(instance.tp))
        pp = max(1, int(instance.pp))
        port = int(instance.port or self.default_port)
        model_path = instance.model_path
        # served-model-name 是 OpenAI API client 看到的模型名，≠ --model-path 路径
        served = instance.served_model_name or model_path
        # 引擎 task（_plan 经 adapter.task_for(model_type) 填到 instance.task）→ 类别
        category = self.category_for_task(instance.task)

        if category == ModelType.IMAGE:
            return self._image_start_args(
                instance, tp, pp, port, model_path, served, engine_params, engine_version=engine_version
            )

        if category == ModelType.STT:
            return self._stt_start_args(
                instance, tp, port, model_path, served, engine_params, engine_version=engine_version
            )

        args: list[str] = [
            "--model-path",
            str(model_path),
            "--served-model-name",
            str(served),
            "--host",
            "0.0.0.0",
            "--port",
            str(port),
            "--tp-size",
            str(tp),
        ]
        if pp > 1:
            # --pp-size 0.4.7 起才有：更早镜像没有 pp 概念，传了必炸 argparse（烧完下载和
            # 卡租约才死）。判据与 inspect 的 supported_parallel_at 同源（supported_parallel
            # 白名单按版本折算），显示门与组装门不会漂
            if "pp" not in self.supported_parallel_at(engine_version):
                raise LLMPodValidationError(
                    f"SGLang {engine_version} 不支持流水线并行（--pp-size 0.4.7 起才有）；请升镜像或 pp=1"
                )
            args += ["--pp-size", str(pp)]

        # 引擎 task（_plan 经 adapter.task_for(model_type) 填到 instance.task）：
        # embed / rerank 均走 SGLang --is-embedding（embedding 服务器同时暴露
        # /v1/embeddings、/v1/rerank、/v1/score）。generate 走默认，无需显式传。
        # 上下文长度（影响 KV cache 占用 + SGLang --context-length）。
        # embedding/rerank（无 KV cache）不传——config 自带 max_position，硬传超限拒启
        # （对齐 vLLM 的 has_kv_cache 守卫）。
        if topology.max_model_len and ModelType.has_kv_cache(category):
            args += ["--context-length", str(int(topology.max_model_len))]

        if category in (ModelType.EMBEDDING, ModelType.RERANK):
            args.append("--is-embedding")
        else:
            # 解析器交给引擎自检：``auto`` 按模型自己的 chat template 判定，检测不出来时
            # 只警告并禁用（sglang ``entrypoints/engine.py``），不是硬失败。因此任何模型都能
            # 安全带上——不需要我们维护「家族 → 解析器名」映射，也避开了各后端词表不同
            # （SGLang 的 ``qwen25`` / ``deepseek-r1`` vs vLLM 的 ``qwen3_coder`` / ``deepseek_r1``）。
            # 不设时开启思考的模型会把思考内容混进正文，工具调用也解析不出来。
            # ``auto`` 是否在 choices 里由 ``inference_images.json`` 的 ``engine_versions``
            # 词表判定（0.5.12 才加入，0.4.x/0.5.11 传 auto 会被 argparse 拒启；0.4.2 连
            # ``--reasoning-parser`` flag 都没有）。旧镜像两个 flag 都不注入：解析器缺失
            # 只是思考混正文/工具不可用，起不来才是事故。要精确解析器，用户在引擎参数里
            # 自己给（两个 flag 非 protected）。版本未知/未收录按最新词表（维持既有行为）。
            vocab = engine_vocab(self.engine_name, engine_version)
            if vocab is None or vocab.parser_auto:
                args += ["--tool-call-parser", "auto", "--reasoning-parser", "auto"]

        # 多机：SGLang 用 --nnodes/--node-rank/--dist-init-addr（非 vLLM 的 master-addr/port）
        nnodes = instance.nnodes
        if nnodes > 1:
            if not self.supports_multinode_at(engine_version):
                raise LLMPodValidationError(
                    f"SGLang {engine_version} 不支持平台的多机部署参数（请使用支持 --dist-init-addr 的镜像或 nnodes=1）"
                )
            node_rank = instance.node_rank
            master_addr = instance.master_addr
            master_port = int(instance.master_port or self.default_master_port)
            args += [
                "--nnodes",
                str(nnodes),
                "--node-rank",
                str(node_rank),
                "--dist-init-addr",
                f"{master_addr}:{master_port}",
            ]

        # 显存占比：--mem-fraction-static（对齐 ledger reserved）；生效值已写进 instance.vram_percent
        vram_percent = getattr(instance, "vram_percent", None) or SGLangAdapter.default_gpu_memory_utilization
        args += ["--mem-fraction-static", str(vram_percent)]

        # Prometheus 指标开关：SGLang 各版本默认 enable_metrics=False，不开则 /metrics
        # 404，中央 scraper 采不到 KV 水位/排队。该 flag 自 0.4.x 起存在；词表标明
        # 更早版本时跳过，避免 argparse 因未知 flag 拒绝启动。
        vocab = engine_vocab(self.engine_name, engine_version)
        if vocab is None or vocab.metrics_flag:
            args.append("--enable-metrics")

        # 用户引擎参数（最高覆盖）：仅追加用户显式声明的额外 flag（不覆盖系统必控项）
        extra = list(engine_params.get("extra_args") or [])
        return fill_absent_args(args, extra)

    def _stt_start_args(
        self,
        instance: InstanceSpec,
        tp: int,
        port: int,
        model_path,
        served,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        """语音识别（Whisper / Qwen3-ASR）参数集：沿用 llm 后端与模块入口，只带必要 flag。

        SGLang 主库把 ASR 模型当普通 LLM 服务（内置后端只有 ``llm`` / ``diffusion``），
        故不需要 ``--model-type`` / ``--enable-multimodal``——与文生图走 diffusion 子命令
        的情况不同，入口仍是 ``python3 -m sglang.launch_server``。

        **不注入 chat 侧 flag**：``--context-length``（转写的序列长度由模型/音频决定）、
        ``--tool-call-parser`` / ``--reasoning-parser``（无对话输出）、``--is-embedding``
        （转写不是 pooling 任务）对转写均无意义。``--mem-fraction-static`` 与
        ``--enable-metrics`` 照常注入——转写在 llm 后端上，两个 flag 都合法，且账本预留与
        实例监控依赖它们（metrics 不开则中央 scraper 抓不到该实例）。

        版本门控按 ``stt_min_engine_version``：更旧的镜像没有 ``/v1/audio/transcriptions``，
        端点声明了也是永远 404；失败发生在下载与卡租约之后，故组装期先拒。版本未知
        （None/未收录）不门控——与文生图分支的既有姿态一致，缺数据不卡。
        """
        if engine_version and version_key(engine_version) < version_key(self.stt_min_engine_version):
            raise LLMPodValidationError(
                f"SGLang {engine_version} 不支持语音识别端点（/v1/audio/transcriptions 需 "
                f"≥{self.stt_min_engine_version}）；请升镜像"
            )

        args: list[str] = [
            "--model-path",
            str(model_path),
            "--served-model-name",
            str(served),
            "--host",
            "0.0.0.0",
            "--port",
            str(port),
        ]
        if tp > 1:
            args += ["--tp-size", str(tp)]

        # 显存占比：与 chat 分支同源（账本 reserved 已按 instance.vram_percent 预扣）
        vram_percent = getattr(instance, "vram_percent", None) or SGLangAdapter.default_gpu_memory_utilization
        args += ["--mem-fraction-static", str(vram_percent)]

        # Prometheus 指标开关：判据与 chat 分支同源（词表标明更早版本无此 flag 时跳过）
        vocab = engine_vocab(self.engine_name, engine_version)
        if vocab is None or vocab.metrics_flag:
            args.append("--enable-metrics")

        extra = list(engine_params.get("extra_args") or [])
        return fill_absent_args(args, extra)

    def _image_start_args(
        self,
        instance: InstanceSpec,
        tp: int,
        pp: int,
        port: int,
        model_path,
        served,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        """文生图参数集：CLI ``sglang serve`` 形态，只带本类别需要的 flag。

        显式 ``--model-type diffusion`` 不依赖按 model_index.json 自动探测；
        ``--output-path ""`` 关闭落盘——网关强制 b64_json，图片直接在响应里。
        不注入 chat 侧任何 flag（解析器/context-length/--is-embedding/metrics），
        也不注入 ``--mem-fraction-static``（diffusion server 不接受 LLM flag，注入会在
        argparse 崩；见 ``image_min_engine_version`` 旁注）。账本仍按默认占比保守预留。

        版本门控按 ``image_min_engine_version``：该版本以下的镜像缺上述 flag 中的至少一个，
        拼出来的命令起不来，且失败发生在下载与卡租约之后，故组装期先拒。版本未知
        （None/未收录）不门控——与 ``--pp-size`` 的既有姿态一致，缺数据不卡。
        """
        if engine_version and version_key(engine_version) < version_key(self.image_min_engine_version):
            raise LLMPodValidationError(
                f"SGLang {engine_version} 不支持文生图所需的启动参数（需 ≥{self.image_min_engine_version}）；请升镜像"
            )
        if pp > 1:
            raise LLMPodValidationError(f"SGLang 文生图不支持流水线并行（pp={pp}）；请设 pp=1")
        if instance.nnodes and instance.nnodes > 1:
            raise LLMPodValidationError(
                f"SGLang 文生图不支持平台的多机部署参数（nnodes={instance.nnodes}）；请设 nnodes=1"
            )

        args: list[str] = [
            "--model-path",
            str(model_path),
            "--served-model-name",
            str(served),
            "--host",
            "0.0.0.0",
            "--port",
            str(port),
            "--model-type",
            "diffusion",
            "--output-path",
            "",
        ]
        # 架构命中才补 --model-id（理由见 _IMAGE_MODEL_ID_BY_ARCHITECTURE 旁注）；
        # 查不到就不补，退回 sglang 自动探测（保持原行为）。
        model_id = _IMAGE_MODEL_ID_BY_ARCHITECTURE.get((instance.model_architecture or "").casefold())
        if model_id:
            args += ["--model-id", model_id]
        if tp > 1:
            # diffusion server 的 ``num_gpus`` 与 ``tp_size`` 是两个独立字段，前者默认 1，
            # 且不会从设备数或 tp 反推；``_validate_parallelism`` 硬校验
            # ``num_gpus % (dp_size * tp_size * cfg_parallel_degree) == 0``，只发 --tp-size
            # 会在构造期 ValueError（1 % 2）。故世界大小必须显式给 --num-gpus。
            args += ["--num-gpus", str(tp), "--tp-size", str(tp)]

        extra = list(engine_params.get("extra_args") or [])
        return fill_absent_args(args, extra)
