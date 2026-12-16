"""vLLM 引擎适配器。

多机 worker 加 --headless，rank-0 先行（coordinate_mode=initialize_later）。
"""

from __future__ import annotations

import json
import re

from llmpod.apps.manager.deployment.engine.base import (
    KVCacheDtypeOption,
    ParamSuggestion,
    fill_absent_args,
    has_flag,
    rocm_device_config,
)
from llmpod.apps.manager.deployment.command import command_needs_shell
from llmpod.apps.manager.deployment.engine.vllm_base import VLLMBaseAdapter
from llmpod.apps.manager.deployment.image_catalog import engine_vocab, version_key
from llmpod.apps.manager.deployment.schemas import DeviceConfig, EngineConfig, InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import (
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_RERANK,
    OPENAI_RESPONSES,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_AUDIO_TRANSLATIONS,
)
from llmpod.core.exceptions import LLMPodValidationError

# 并发序列上限的平台默认值：它决定 CUDA graph 要捕获多少个 batch 尺寸（见 assemble_args）。
DEFAULT_MAX_NUM_SEQS = 32

# --compilation-config 的 cudagraph_mode 键 vLLM 0.11 起才有（更早是
# use_cudagraph/full_cuda_graph 那一套，收到未知键会被拒启）。
_CUDAGRAPH_MODE_MIN_VERSION = (0, 11, 0)

# 合并结果里已有任一 CUDA graph / 编译档位开关时，平台不再补 --compilation-config：
# 同时给 --enforce-eager 会让 vLLM 语义冲突拒启；用户给了 --optimization-level 时再补
# 这条等于用显式值盖掉所选档位的 cudagraph_mode（vLLM 只给未显式设置的字段套档位默认值）。
# -O 是 --optimization-level 的短写（0.12 起；连写 -O0 / -O3 由 assemble_args 归并），
# -cc 是 --compilation-config 的短写。
_CUDAGRAPH_FLAGS = {"--compilation-config", "-cc", "-O", "--optimization-level", "--enforce-eager"}


class VLLMAdapter(VLLMBaseAdapter):
    """vLLM 适配器。"""

    supported_formats = ["safetensors"]
    # cann = Ascend NPU（vllm-ascend；按所选 cann 卡启用）；rocm = AMD GPU
    supported_gpu_archs = ["nvidia", "cann", "rocm"]
    supported_categories = [
        ModelType.LLM,
        ModelType.MULTIMODAL,
        ModelType.EMBEDDING,
        ModelType.RERANK,
        ModelType.STT,  # 语音识别（主仓库原生 /v1/audio/transcriptions；Whisper 等）
    ]
    supported_operations = [
        OPENAI_CHAT,
        OPENAI_RESPONSES,
        OPENAI_EMBEDDINGS,
        OPENAI_RERANK,
        OPENAI_AUDIO_TRANSCRIPTIONS,
        OPENAI_AUDIO_TRANSLATIONS,
    ]
    supported_parallel = ["tp", "pp"]  # ep 未测不声明；cann 的 pp 硬拒见 single_node_arch_labels
    supports_multinode = True  # nvidia 走 torch-elastic；cann 的多机硬拒见 single_node_arch_labels
    # 只支持单机的软件栈：cann 分支从未组装多机 rendezvous 五件套，放行只会拉起互不相识的
    # 单机容器各自挂死——判定与文案由基类统一出。rocm 走同一条 elastic 路径（RCCL 通信，
    # 未真机验证）：容器起不来/超时可见，不做架构级拦截。
    single_node_arch_labels = {"cann": "Ascend(cann)"}
    trust_remote_code_flag = "--trust-remote-code"
    supported_features = []
    # vLLM task 词汇（引擎自己的词，value 不用全局枚举）：generate→/v1/chat/completions；
    # embed→/v1/embeddings；classify(cross-encoder)→/v1/rerank+/v1/score；
    # transcribe→/v1/audio/transcriptions（主仓库）。
    type_to_task = {
        ModelType.LLM: "generate",
        ModelType.MULTIMODAL: "generate",
        ModelType.EMBEDDING: "embed",
        ModelType.RERANK: "classify",
        ModelType.STT: "transcription",
    }

    category_engine_floors = {ModelType.STT: "0.7.3"}
    category_parallel = {ModelType.STT: ["tp"]}
    single_node_categories = frozenset({ModelType.STT})

    # 系统必控 flag（与 generate_start_args 硬编码集一致；用户 extra_args 同名被忽略并告警）
    protected_flags = [
        "--model",
        "--served-model-name",
        "--host",
        "--port",
        "--tensor-parallel-size",
        "--pipeline-parallel-size",
        "--max-model-len",
        "--runner",
        "--convert",
        "--task",
        "--nnodes",
        "--node-rank",
        "--master-addr",
        "--master-port",
        "--headless",
    ]  # 推荐自由参数（均非 protected）。--gpu-memory-utilization 不在 protected：它是用户熟悉的
    # 显存占比取值依据，可在前端 args 预览直接改（账本预留经 memory_utilization_from 跟随其值）。
    # chip 只保证「能拼出 flag」——实际可用性由镜像 tag 的引擎版本决定（如 KV 卸载两件套需
    # vLLM ≥0.11，旧镜像要走 LMCache 连接器路线）；Ascend(cann) 路径对 fp8 类特性支持有限。

    # 完整启动命令回显时换成占位符的参数（部署期逐实例回填）
    command_placeholder_flags = {
        **VLLMBaseAdapter.command_placeholder_flags,
        "--pipeline-parallel-size": "{pp}",
        "--nnodes": "{nnodes}",
        "--node-rank": "{node_rank}",
        "--master-addr": "{master_addr}",
        "--master-port": "{master_port}",
    }
    multinode_command_placeholders = ["headless"]
    # 吃 JSON 值的引擎 flag：完整命令模式下值丢了引号会在引擎启动期崩，预检期先拦
    # （--compilation-config 的短写 -O 允许纯数字档位，由用户自行保证）
    command_json_value_flags = {
        "--compilation-config",
        "--hf-overrides",
        "--engram-config",
        "--speculative-config",
        "--mm-processor-kwargs",
        "--default-chat-template-kwargs",
        "--limit-mm-per-prompt",
        "--override-generation-config",
    }

    param_suggestions = [
        ParamSuggestion(name="--trust-remote-code", hint="信任远程代码"),
        ParamSuggestion(name="--quantization", hint="量化方案", choices=["awq", "gptq", "fp8"]),
        ParamSuggestion(name="--dtype", hint="计算精度", choices=["auto", "half", "bfloat16", "float16"]),
        ParamSuggestion(name="--enforce-eager", hint="禁用 CUDA graph"),
        # ---- 前缀缓存 ----
        ParamSuggestion(name="--enable-prefix-caching", hint="启用前缀缓存"),
        ParamSuggestion(name="--no-enable-prefix-caching", hint="关闭前缀缓存"),
        ParamSuggestion(
            name="--prefix-caching-hash-algo",
            hint="前缀块哈希算法",
            choices=["sha256", "xxhash", "sha256_cbor", "xxhash_cbor"],
        ),
        ParamSuggestion(name="--prefix-match-unit", hint="前缀命中最小 token 数"),
        # ---- KV cache 量化 ----
        ParamSuggestion(
            name="--kv-cache-dtype",
            hint="KV cache 存储精度",
            choices=["auto", "fp8", "fp8_e5m2", "fp8_e4m3"],
        ),
        ParamSuggestion(name="--kv-cache-dtype-skip-layers", hint="跳过量化的层"),
        # ---- KV cache 卸载至 CPU 内存 ----
        ParamSuggestion(name="--kv-offloading-size", hint="KV 卸载至 CPU 内存（GiB）"),
        ParamSuggestion(
            name="--kv-offloading-backend",
            hint="KV 卸载后端",
            choices=["native", "lmcache"],
        ),
        ParamSuggestion(name="--kv-transfer-config", hint="KV 连接器 JSON 配置"),
        # ---- n-gram 嵌入表（Qwen4Exp PLE）----
        # disk_offload 键与 flag 本身都要 v0.34.0 镜像（catalog 已收；更早镜像带上会拒启）
        ParamSuggestion(
            name="--engram-config",
            hint="n-gram嵌入表驻留位置",
            default='{"disk_offload":true}',
        ),
        # ---- 思考模式 / 投机解码 ----
        # chat template 渲染的默认入参（与请求级 chat_template_kwargs 合并，请求值优先）；
        # enable_thinking 是 Qwen3 / Qwen4Exp 系的思考开关，vLLM 的 qwen3 推理解析器也靠它。
        # JSON 值 flag：完整命令模式丢了引号由 command_json_value_flags 预检拦下。
        ParamSuggestion(
            name="--default-chat-template-kwargs",
            hint="思考模式默认开关",
            default='{"enable_thinking": false}',
        ),
        # 投机解码：ngram 按提示里的 n-gram 猜下一段、不需要草稿模型，任何模型都能开；
        # eagle / mtp 还要草稿模型路径，平台只挂主模型目录。num_speculative_tokens 是每步猜的 token 数
        ParamSuggestion(
            name="--speculative-config",
            hint="投机解码配置",
            default='{"method":"ngram","num_speculative_tokens":5}',
        ),
        # ---- 注意力 / 编译 / 调度 ----
        # 注意力后端名是 vLLM 的 AttentionBackendEnum 成员名（0.13 起才有该 flag）
        ParamSuggestion(
            name="--attention-backend",
            hint="注意力后端",
            choices=["FLASH_ATTN", "FLASHINFER", "TRITON_ATTN", "FLEX_ATTENTION"],
        ),
        # 编译与 CUDA graph 档位（-O 短写）：0=不编译不捕获、1=Piecewise 图、2/3=全量图（上游默认 2）。
        # 用户选了档位，平台就不再补 FULL_DECODE_ONLY 的 compilation-config（见 _CUDAGRAPH_FLAGS）
        ParamSuggestion(name="--optimization-level", hint="编译与 CUDA graph 档位", choices=["0", "1", "2", "3"]),
        # 0.17 起：interactivity 小批量低延迟（细粒度 CUDA graph）、throughput 高并发吞吐
        ParamSuggestion(
            name="--performance-mode",
            hint="性能取向",
            choices=["balanced", "interactivity", "throughput"],
        ),
        ParamSuggestion(name="--scheduling-policy", hint="调度策略", choices=["fcfs", "priority"]),
        # 多卡 NCCL 走自定义 all-reduce，个别机型/驱动组合会卡死在通信上，用它排除
        ParamSuggestion(name="--disable-custom-all-reduce", hint="关闭自定义 all-reduce"),
        # 流式多少个 token 吐一个 chunk（默认 1）；调大减少 SSE 帧数换吞吐
        ParamSuggestion(name="--stream-interval", hint="流式输出间隔（token 数）"),
        # 分块预填充默认开；关掉后 max_num_batched_tokens 必须不小于 max_model_len，否则拒启
        ParamSuggestion(name="--no-enable-chunked-prefill", hint="关闭分块预填充"),
        # ---- 多模态 ----
        # HF 预处理器入参：max_pixels 是 2080Ti 跑 Qwen3.6-35B 的实测可用值（默认值高得多）
        ParamSuggestion(
            name="--mm-processor-kwargs",
            hint="多模态预处理参数",
            default='{"max_pixels": 1003520}',
        ),
        # 每个请求每种模态的输入条数上限。V1 引擎默认 999，但 V0（默认走 V0 的旧镜像）
        # 每种模态只许 1 条——多图请求在旧镜像上必须显式给
        ParamSuggestion(
            name="--limit-mm-per-prompt",
            hint="每请求多模态输入上限",
            default='{"image": 16, "video": 2}',
        ),
        # ---- 采样 ----
        # 采样默认值的来源：auto=按模型 generation_config.json、vllm=忽略它用 vLLM 内置值
        ParamSuggestion(name="--generation-config", hint="采样默认值来源", choices=["auto", "vllm"]),
        # 覆盖模型 generation_config.json 里的采样默认值（temperature / top_p / repetition_penalty …）
        ParamSuggestion(
            name="--override-generation-config",
            hint="覆盖模型默认采样参数",
            default='{"temperature": 0.7}',
        ),
        # 请求 logprobs 的上限（默认 20）；客户端要更多 top logprobs 时调高
        ParamSuggestion(name="--max-logprobs", hint="logprobs 上限", default="20"),
        # ---- tool calling / 推理输出解析器 ----
        # 平台已按模型家族给默认值（Qwen3 / Qwen4Exp 系 → qwen3_coder + qwen3，其余 → hermes
        # 且不设推理解析器，见 _FAMILY_PARSERS）；这里列的是**手动微调**用的常用值，前端是
        # AutoComplete，可自行输入完整集合里的其它值。写错的名字会让 vLLM 启动期抛 KeyError
        # 直接拒启。
        ParamSuggestion(
            name="--tool-call-parser",
            hint="工具调用解析器",
            default="hermes",
            choices=[
                "hermes",
                "qwen3_coder",
                "qwen3_xml",
                "deepseek_v3",
                "glm45",
                "llama3_json",
                "llama4_json",
                "mistral",
                "kimi_k2",
                "minimax_m2",
                "openai",
                "pythonic",
                "granite",
                "internlm",
            ],
        ),
        ParamSuggestion(
            name="--reasoning-parser",
            hint="推理内容解析器",
            choices=[
                "qwen3",
                "deepseek_r1",
                "deepseek_v3",
                "glm45",
                "kimi_k2",
                "minimax_m2",
                "mistral",
                "openai_gptoss",
                "granite",
            ],
        ),
        # ---- 显存/调度常用 ----
        ParamSuggestion(name="--block-size", hint="KV 块大小（tokens）"),
        ParamSuggestion(name="--max-num-seqs", hint="单实例并发序列上限"),
        ParamSuggestion(name="--max-num-batched-tokens", hint="单个 batch 的 token 上限"),
        ParamSuggestion(name="--cpu-offload-gb", hint="权重卸载至 CPU（GiB/卡）"),
        ParamSuggestion(name="--kv-cache-memory-bytes", hint="每卡 KV cache 字节预算"),
    ]

    # KV cache 精度支持矩阵：前端 Step2 高级参数下拉 + 显存估算折算同源。
    # 首项空值 = 默认不量化（不写 flag）；fp8 系列把 KV 压到 1 字节/元素，容量约翻倍，
    # 需 CUDA 11.8+（Ascend 310P 不支持，由选项 hint 提示）。
    kv_cache_dtype_flags = ["--kv-cache-dtype"]
    kv_cache_dtype_options = [
        KVCacheDtypeOption(value="", label="默认(不量化)", hint="KV 按模型原始精度存储"),
        KVCacheDtypeOption(
            value="fp8_e4m3",
            label="FP8 E4M3",
            dtype_bytes=1.0,
            args=["--kv-cache-dtype", "fp8_e4m3"],
            hint="KV 约减半；精度更高（310P 不支持）",
        ),
        KVCacheDtypeOption(
            value="fp8_e5m2",
            label="FP8 E5M2",
            dtype_bytes=1.0,
            args=["--kv-cache-dtype", "fp8_e5m2"],
            hint="KV 约减半；动态范围大（310P 不支持）",
        ),
    ]

    entrypoint = None  # nvidia 镜像自带 ["vllm","serve"]；cann 镜像自带 bash-source 入口（exec "$@"）

    default_master_port = 29501  # rendezvous（非 29500）
    # vLLM serve 自带 anthropic 兼容层（/v1/messages 与 openai 面同进程同端口，无需启动 flag）；
    # /v1/responses 同理。responses 地板 0.15.0（0.14.2 无——GitHub tag 逐版核验
    # responses/api_router.py 且 0.15.1 起无条件挂载；0.23.0/0.26.0/0.27.1/0.30.0/0.34.0
    # 本地镜像工件复核，0.34.0 真机 E2E 全通）
    supported_protocols = ["openai", "anthropic"]
    # vllm/entrypoints/openai/api_server.py 在 v0.9.1 无 /v1/audio/translations，
    # v0.9.2 开始注册。v0.34.0 + Whisper Small 已验证整包和流式翻译。
    protocol_floors = {OPENAI_RESPONSES: "0.15.0", OPENAI_AUDIO_TRANSLATIONS: "0.9.2"}
    default_protocol = "openai"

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
        faces = super().faces_for(family, model_type, engine_version, architecture, model_ref=model_ref)
        if OPENAI_AUDIO_TRANSLATIONS in faces:
            # 多语言 Whisper 才能译为英文。.en 和 turbo 共用同一架构但仅适合转写。
            whisper = (architecture or "").casefold() in {"whisperforconditionalgeneration", "whisper"}
            if not whisper or re.search(r"(?i)(?:\.en|turbo|distil-whisper)\b", model_ref or ""):
                faces.remove(OPENAI_AUDIO_TRANSLATIONS)
        return faces

    # tool calling 解析器兜底值：对多数 instruct 模型合适，也是未知家族的默认值。
    # --enable-auto-tool-choice 必须配 --tool-call-parser（vLLM 启动即强校验），故不能为 None。
    # hermes 自 0.7.x 起注册在册（各版本 registry 均有），是全版本安全的兜底。
    default_tool_call_parser = "hermes"
    # 家族专属解析器（架构前缀小写 → (tool-call, reasoning)）。只收录有明确依据的家族：
    # Qwen3 / Qwen4Exp 把 ``<think>`` 写在 **prompt** 里、模型输出只剩 ``</think>``，因此它
    # 们的思考内容必须靠 ``--reasoning-parser qwen3`` 单独切出来，用通用 hermes + 不设推理
    # 解析器会让思考混进正文。反过来给非 Qwen3 模型塞 qwen3 解析器更有害——vLLM 的语法机
    # 起始即 reasoning 态（``vllm/parser/qwen3.py`` 的 ``initial_state``），输出里没有
    # think 标签时整段正文会被判成 reasoning、``content`` 返回 null（见 vLLM 自带用例
    # WITHOUT_THINK）。所以按架构门控，未知家族一律走通用兜底且不设推理解析器。
    # 名字是否存在于目标镜像的 registry 由 ``inference_images.json`` 的 ``engine_versions``
    # 词表判定（版本词表是文件不是代码：上游各版本增删/改名解析器，改数据即可）；
    # 词表里没有的名字逐项回落：工具解析器退 hermes、推理解析器不设（思考混正文是能力
    # 缺失，起不来才是事故）。
    # Qwen4Exp（Qwen3.8-Flash 一族，带 PLE n-gram 嵌入表）沿用 Qwen3 的思考与工具调用
    # 语法——chat template 同用 enable_thinking 开关，vLLM 也未注册独立的 qwen4 解析器，
    # 故与 Qwen3 给同一对；前缀 qwen4exp 覆盖 Qwen4ExpForCausalLM 与 VL 变体
    # （Qwen4ExpForConditionalGeneration）。
    _FAMILY_PARSERS: tuple[tuple[str, str, str | None], ...] = (
        ("qwen3", "qwen3_coder", "qwen3"),
        ("qwen4exp", "qwen3_coder", "qwen3"),
    )

    def parsers_for(self, architecture: str | None, engine_version: str | None = None) -> tuple[str, str | None]:
        """``(tool-call-parser, reasoning-parser)``：未知家族 → 通用兜底 + 不设推理解析器。

        家族解析器还按镜像版本查 ``engine_versions`` 词表（版本未知/未收录按最新词表）：
        名表里没有的名字，工具解析器回落 hermes、推理解析器退到不设。引擎键取
        ``engine_name``（注册表注入的唯一定义处，与镜像解析同键）。
        """
        arch = str(architecture or "").lower()
        tool, reasoning = self.default_tool_call_parser, None
        for prefix, family_tool, family_reasoning in self._FAMILY_PARSERS:
            if arch.startswith(prefix):
                tool, reasoning = family_tool, family_reasoning
                break
        vocab = engine_vocab(self.engine_name, engine_version)
        if vocab is not None:
            if vocab.tool_parsers is not None and tool not in vocab.tool_parsers:
                tool = self.default_tool_call_parser
            if vocab.reasoning_parsers is not None and reasoning not in vocab.reasoning_parsers:
                reasoning = None
        return tool, reasoning

    # 显存占比 flag：用户熟悉的首要依据（账本预留与注入均取它）
    memory_utilization_flag = "--gpu-memory-utilization"

    @classmethod
    def validate_cross_node(cls, tp: int, pp: int, nnodes: int) -> None:
        """vLLM torch-elastic：pp 参与跨机分摊——总并行度 tp×pp 整除 nnodes 即可
        （tp=1/pp=2/nnodes=2 每节点 1 卡合法）。"""
        if (tp * pp) % nnodes != 0:
            raise LLMPodValidationError(
                f"topology.tp×pp({tp}×{pp}) 必须能被 nnodes({nnodes}) 整除（每节点 tp×pp/nnodes 卡）"
            )

    @classmethod
    def build_device_config(cls, instance: InstanceSpec, gpu_arch: str) -> DeviceConfig:
        if gpu_arch == "rocm":
            return rocm_device_config(instance)
        if gpu_arch == "cann":
            # Ascend：ascend-docker-runtime + /dev/davinci* + 宿主 driver/dcmi 挂载。
            # gpus=None（不走 nvidia device_requests）；NPU 由 runtime + extra_devices 注入。
            npu_ids = list(instance.assigned_gpus or [0])
            return DeviceConfig(
                runtime="ascend",
                gpus=None,
                driver_mounts=[
                    "/usr/local/Ascend/driver/lib64:/usr/local/Ascend/driver/lib64:ro",
                    "/usr/local/Ascend/driver/version.info:/usr/local/Ascend/driver/version.info:ro",
                    "/usr/local/dcmi:/usr/local/dcmi:ro",
                    "/usr/local/bin/npu-smi:/usr/local/bin/npu-smi:ro",
                    "/etc/ascend_install.info:/etc/ascend_install.info:ro",
                ],
                extra_devices=(
                    [f"/dev/davinci{i}:/dev/davinci{i}:rwm" for i in npu_ids]
                    + [
                        "/dev/davinci_manager:/dev/davinci_manager:rwm",
                        "/dev/devmm_svm:/dev/devmm_svm:rwm",
                        "/dev/hisi_hdc:/dev/hisi_hdc:rwm",
                    ]
                ),
                privileged=False,
                cap_add=[],
            )
        return super().build_device_config(instance, gpu_arch)

    @classmethod
    def build_env(
        cls,
        instance: InstanceSpec,
        topology: Topology,
        engine_config: EngineConfig,
        health_timeout_s: int = 600,
    ) -> dict:
        if (instance.gpu_arch or "nvidia") == "cann":
            # Ascend：只设适配器能定的那部分。显存分配策略（PYTORCH_NPU_ALLOC_CONF）留给
            # 镜像 catalog 声明——本层是 system 层，会盖掉 image 层，在这里写死等于让 catalog
            # 里按卡型分开调的声明全部失效。catalog 未命中（用户固定自带镜像）时 env 整层
            # 缺失，兜一条通用值（与 catalog 各条目同款，宁可保守不可裸奔——NPU 碎片化 OOM）
            env = {
                "PYTORCH_NPU_ALLOC_CONF": "expandable_segments:True",
                # 全部分配到的 NPU 逗号串——与 build_device_config 的 /dev/davinci* 挂载
                # 同一口径：只曝第一张会让 vllm-ascend 可见设备数 < tp，多卡部署初始化必败
                "ASCEND_VISIBLE_DEVICES": ",".join(str(i) for i in (instance.assigned_gpus or [0])),
                "VLLM_ENGINE_READY_TIMEOUT_S": cls._ready_timeout(health_timeout_s),
            }
            return env
        return super().build_env(instance, topology, engine_config, health_timeout_s)

    # ---- 启动参数----

    def _ascend_args(self, instance: InstanceSpec) -> list[str]:
        """Ascend 镜像保留引导入口，命令使用位置参数指定模型，310P3 需要 half。"""
        # 逐实例校验，异构副本的其他分片可以使用不同的并行形状。
        own = Topology(
            tp=max(1, int(instance.tp or 1)),
            pp=max(1, int(instance.pp or 1)),
            nnodes=max(1, int(instance.nnodes or 1)),
        )
        conflict = self.topology_conflict("cann", own)
        if conflict is not None:
            raise LLMPodValidationError(f"{conflict}；请单机 pp=1 或换 nvidia 部署")
        return [
            *self.command_prefix,
            str(instance.model_path),
            "--served-model-name",
            str(instance.served_model_name or instance.model_path),
            "--host",
            "0.0.0.0",
            "--port",
            str(int(instance.port or self.default_port)),
            "--dtype",
            "half",
        ]

    def _pooling_args(self, task: str, engine_version: str | None = None) -> list[str]:
        """embedding/rerank 任务的启动参数：vLLM 新版本弃用 --task，改用
        ``--runner pooling --convert <task>``（embed→/v1/embeddings、classify→
        /v1/rerank+/v1/score）。词表档位查 ``engine_versions`` 的 ``pooling_flags``
        （0.11 前的镜像不认 runner/convert、走旧词表 ``--task embed/classify``——两组
        取值自 0.7.3 起就都在；版本未知/未收录按新词表）。同时不传 --max-model-len：
        这两类模型 config 自带 max_position_embeddings（如 reranker 常为 512），
        硬传超限会拒启。

        classify 额外补 ``--hf-overrides``（ForCausalLM 架构 reranker 的在线
        转换头，vLLM 0.27.1 源码核实的两道门槛），仅新词表路径带——转换头协议
        是新版适配器 API，旧版 classify 按自带逻辑跑、强传未知键只会添乱：
        - ``num_labels=1``：``enable_scoring_api`` 仅在 classify num_labels==1
          时注册 /rerank、/score 路由（config 缺省时 transformers 补 2 → 404）；
        - ``method=from_2_way_softmax + classifier_from_token``：权重无分类头
          （只有 true/false token id，见模型 ``1_LogitScore/config.json``），
          让 vLLM 用 true/false token 的 lm_head 差在线构造 score 头
          （``adapters.SequenceClassificationConfig`` 同一约定，参考
          huggingface.co/Qwen/Qwen3-Reranker-0.6B/discussions/3）。
        token id 是 Qwen 系 reranker 的出厂值（"false"/"true"），跨词表稳定。
        """
        vocab = engine_vocab(self.engine_name, engine_version)
        if vocab is not None and vocab.pooling_flags == "task":
            return ["--task", task]
        args = ["--runner", "pooling", "--convert", task]
        if task == "classify":
            overrides = json.dumps(
                {
                    "num_labels": 1,
                    "method": "from_2_way_softmax",
                    "classifier_from_token": ["false", "true"],
                }
            )
            args += ["--hf-overrides", overrides]
        return args

    @staticmethod
    def _vram_percent_args(instance: InstanceSpec) -> list[str]:
        """注入 --gpu-memory-utilization（= 生效显存占比，对齐 ledger reserved）。

        生效值已由编排器解析好写进 ``instance.vram_percent``（用户 extra_args 优先 > 引擎默认）；
        恒注入让用户在前端 args 预览里看到这个熟悉的引擎 flag 并可直接改。
        """
        vram_percent = getattr(instance, "vram_percent", None) or VLLMAdapter.default_gpu_memory_utilization
        return ["--gpu-memory-utilization", str(vram_percent)]

    def assemble_args(
        self,
        instance: InstanceSpec,
        topology: Topology,
        image_entry,
        engine_params: dict,
    ) -> list[str]:
        """三层合并之后，再补平台默认的并发上限与 CUDA graph 模式。

        放在合并之后而不是 ``generate_start_args`` 里，是因为「用户/镜像是否已经声明」
        只有合并结果说了算；在生成侧判断看不到 image 层，会多出一套并行的让位逻辑。

        - ``--max-num-seqs``：决定 CUDA graph 要捕获多少个 batch 尺寸（vLLM 缺省 256
          → 50+ 个），直接关系冷启动时长；合并结果里没有就补 32。
        - ``--compilation-config {"cudagraph_mode": "FULL_DECODE_ONLY"}``：只捕获 decode
          图、prefill 不捕获，换更快的冷启动（代价是 prefill/mixed 少一层 piecewise
          图）。该键 vLLM 0.11 起才有，版本未知一律不补——未知键会被拒启，宁可少
          优化。已有任一 CUDA graph / 编译档位开关（用户或镜像声明）时也不补。
        """
        args = super().assemble_args(instance, topology, image_entry, engine_params)
        # 只给已适配的生成和池化任务补并发与编译默认值。
        if instance.task not in ("generate", "embed", "classify"):
            return args
        flags: set[str] = set()
        for token in args:
            if token.startswith("-"):
                # -O0 / -O3 / -O=2 连写形态归并到 -O（vLLM 没有别的 -O 开头短 flag）
                name = "-O" if token.startswith("-O") else token.split("=", 1)[0]
                flags.add(name)
        if "--max-num-seqs" not in flags:
            args += ["--max-num-seqs", str(DEFAULT_MAX_NUM_SEQS)]
        engine_version = image_entry.engine_version if image_entry else None
        known_recent = bool(engine_version) and version_key(engine_version) >= _CUDAGRAPH_MODE_MIN_VERSION
        is_ascend = (instance.gpu_arch or "nvidia") == "cann"  # vllm-ascend 走 --enforce-eager 语义
        if known_recent and not is_ascend and not flags & _CUDAGRAPH_FLAGS:
            args += ["--compilation-config", json.dumps({"cudagraph_mode": "FULL_DECODE_ONLY"})]
        return args

    def split_command(
        self, tokens: list[str], arch: str, *, engine_version: str | None = None, model_type: str | None = None
    ) -> tuple[list[str] | None, list[str]]:
        """cann 镜像入口是 bash-source 脚本，``vllm serve`` 须留在 args 里，不剥离前缀。"""
        if arch == "cann" and tokens[: len(self.command_prefix)] == self.command_prefix:
            return self.entrypoint, list(tokens)
        return super().split_command(tokens, arch, engine_version=engine_version, model_type=model_type)

    def command_run_argv(
        self,
        rendered: str,
        arch: str,
        *,
        engine_version: str | None = None,
        model_type: str | None = None,
    ) -> tuple[list[str] | None, list[str]]:
        """cann 镜像入口是 bash-source 脚本，含 shell 语法的命令也走 args，保住入口。"""
        if arch == "cann" and command_needs_shell(rendered):
            return None, ["bash", "-c", rendered]
        return super().command_run_argv(rendered, arch, engine_version=engine_version, model_type=model_type)

    def command_placeholder_values(self, inst: InstanceSpec) -> dict[str, str]:
        return {"headless": "--headless" if inst.node_rank > 0 else ""}

    def command_template(self, tokens: list[str], inst: InstanceSpec) -> str:
        """多机模板补 ``{headless}``：head 渲染为空，worker 渲染成 ``--headless``。"""
        template = super().command_template(tokens, inst)
        if inst.nnodes > 1 and "{headless}" not in template:
            template = f"{template} {{headless}}"
        return template

    def generate_start_args(
        self,
        instance: InstanceSpec,
        topology: Topology,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        # 并行度按实例取值，异构副本可以有不同的形状。
        category = self.category_for_task(instance.task)
        ascend = instance.gpu_arch == "cann"
        args = self._ascend_args(instance) if ascend else self._serve_base_args(instance)
        tp = max(1, int(instance.tp))
        pp = max(1, int(instance.pp))
        extra = list(engine_params.get("extra_args") or [])
        transcription = category == ModelType.STT
        if tp > 1 or not topology.is_homogeneous or not (ascend or transcription):
            args += ["--tensor-parallel-size", str(tp)]
        if transcription:
            self.validate_instance_parallel(instance, category, engine_version, label="vLLM 语音识别")
            # Whisper 自行确定上下文上限，显存预算跟随调度结果。
            args += self._vram_percent_args(instance)
            return fill_absent_args(args, extra)
        if pp > 1:
            args += ["--pipeline-parallel-size", str(pp)]

        if category in (ModelType.EMBEDDING, ModelType.RERANK):
            args += self._pooling_args(instance.task, engine_version)
        elif ModelType.is_generative(category):
            if ascend:
                args += ["--enable-prompt-tokens-details", "--max-model-len", str(topology.max_model_len or 4096)]
            else:
                if topology.max_model_len:
                    args += ["--max-model-len", str(topology.max_model_len)]
                args += self._chat_args(instance, extra, engine_version)

        # elastic 由 rank 0 提供 API，其他节点只启动 worker。
        nnodes = instance.nnodes
        if nnodes > 1:
            if not self.supports_multinode_at(engine_version, model_type=category):
                raise LLMPodValidationError(
                    f"vLLM {engine_version} 不支持平台的多机部署（elastic 参数 0.12 起可用；旧版多机仅 Ray 路径，未实现）"
                )
            node_rank = instance.node_rank
            master_addr = instance.master_addr
            master_port = int(instance.master_port or self.default_master_port)
            args += [
                "--nnodes",
                str(nnodes),
                "--node-rank",
                str(node_rank),
                "--master-addr",
                str(master_addr),
                "--master-port",
                str(master_port),
            ]
            if node_rank != 0:
                args.append("--headless")  # worker 不起 API server

        args += self._vram_percent_args(instance)

        return fill_absent_args(args, extra)

    def _chat_args(self, instance: InstanceSpec, extra: list[str], engine_version: str | None) -> list[str]:
        """上报缓存命中量，并按模型家族和镜像版本补全用户未指定的解析器。"""
        args = ["--enable-prompt-tokens-details"]
        tool_parser, reasoning_parser = self.parsers_for(instance.model_architecture, engine_version)
        if not has_flag(extra, "--enable-auto-tool-choice"):
            args.append("--enable-auto-tool-choice")
        if not has_flag(extra, "--tool-call-parser"):
            args += ["--tool-call-parser", tool_parser]
        if reasoning_parser and not has_flag(extra, "--reasoning-parser"):
            args += ["--reasoning-parser", reasoning_parser]
        return args
