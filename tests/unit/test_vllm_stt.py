"""vLLM 适配器的语音识别（STT）能力：与 chat 共用同一 ``vllm`` 引擎与镜像。

STT 不是独立镜像：vLLM 主线原生支持 ``/v1/audio/transcriptions``，Whisper 等模型由引擎
按架构自动识别为转写任务。本文件锁定「合并进 vllm 后按类别分叉」的启动参数行为：
不注入 ``--task``（0.13 起已移除）、不注入 chat 侧 flag、不注入 ``--max-model-len``。
"""

from __future__ import annotations

from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.recommend import recommend_engine
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import OPENAI_AUDIO_TRANSCRIPTIONS, OPENAI_AUDIO_TRANSLATIONS


def _stt_instance(tp: int = 1, port: int = 8000, model_path: str = "/models/whisper", served: str = "whisper"):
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
        task="transcription",  # = VLLMAdapter.task_for("stt")
    )


def _stt_args(*, engine_version: str | None = "0.34.0", max_model_len: int | None = 8192, **kw) -> list[str]:
    inst = _stt_instance(**kw)
    return get_adapter("vllm").generate_start_args(
        inst, Topology(tp=kw.get("tp", 1), max_model_len=max_model_len), {}, engine_version=engine_version
    )


class TestCapabilities:
    def test_stt_category_declared(self):
        a = get_adapter("vllm")
        assert ModelType.STT in a.supported_categories
        a.validate_category(ModelType.STT)  # 不抛

    def test_stt_translation_requires_whisper(self):
        a = get_adapter("vllm")
        assert a.faces_for("openai", ModelType.STT) == [OPENAI_AUDIO_TRANSCRIPTIONS]
        assert a.faces_for("openai", ModelType.STT, "0.34.0", "Qwen3ASRForConditionalGeneration") == [
            OPENAI_AUDIO_TRANSCRIPTIONS
        ]

    def test_whisper_translation_version_and_variants(self):
        a = get_adapter("vllm")
        arch = "WhisperForConditionalGeneration"
        both = [OPENAI_AUDIO_TRANSCRIPTIONS, OPENAI_AUDIO_TRANSLATIONS]
        assert a.faces_for("openai", "stt", "0.9.1", arch) == [OPENAI_AUDIO_TRANSCRIPTIONS]
        assert a.faces_for("openai", "stt", "0.9.2", arch) == both
        assert a.faces_for("openai", "stt", "0.34.0", arch, model_ref="openai/whisper-small") == both
        for ref in ("openai/whisper-small.en", "whisper-large-v3-turbo", "distil-whisper/distil-large-v3"):
            assert a.faces_for("openai", "stt", "0.34.0", arch, model_ref=ref) == [OPENAI_AUDIO_TRANSCRIPTIONS]

    def test_stt_task_vocabulary(self):
        a = get_adapter("vllm")
        assert a.task_for(ModelType.STT) == "transcription"
        assert a.category_for_task("transcription") == ModelType.STT

    def test_stt_recommends_vllm(self):
        assert recommend_engine("stt") == "vllm"

    def test_stt_parallel_vocabulary_tp_pp(self):
        a = get_adapter("vllm")
        assert a.supported_parallel_at("0.34.0", model_type=ModelType.STT) == ["tp", "pp"]

    def test_stt_multinode_supported(self):
        a = get_adapter("vllm")
        assert a.supports_multinode_for(ModelType.STT) is True
        assert a.supports_multinode_at("0.34.0", model_type=ModelType.STT) is True


class TestSttParallel:
    def test_pp_injects_pipeline_parallel_size(self):
        inst = _stt_instance()
        inst.pp = 2
        args = get_adapter("vllm").generate_start_args(inst, Topology(tp=1, pp=2), {}, engine_version="0.34.0")
        assert "--pipeline-parallel-size" in args and "2" in args

    def test_multinode_head_and_worker(self):
        a = get_adapter("vllm")
        head = _stt_instance(tp=2)
        head.nnodes = 2
        head.master_addr = "10.0.0.1"
        head.master_port = 29501
        head_args = a.generate_start_args(head, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        assert head_args[head_args.index("--nnodes") + 1] == "2"
        assert head_args[head_args.index("--node-rank") + 1] == "0"
        assert head_args[head_args.index("--master-addr") + 1] == "10.0.0.1"
        assert head_args[head_args.index("--master-port") + 1] == "29501"
        assert "--tensor-parallel-size" in head_args
        assert "--headless" not in head_args

        worker = _stt_instance(tp=2)
        worker.nnodes = 2
        worker.node_rank = 1
        worker.master_addr = "10.0.0.1"
        worker.master_port = 29501
        worker_args = a.generate_start_args(worker, Topology(tp=2, nnodes=2), {}, engine_version="0.34.0")
        assert worker_args[worker_args.index("--node-rank") + 1] == "1"
        assert "--headless" in worker_args

    def test_multinode_structure_expand_accepts(self):
        insts = get_adapter("vllm").expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.STT)
        assert len(insts) == 2

    def test_pp_validated_for_stt(self):
        get_adapter("vllm").validate_parallel(Topology(tp=1, pp=2), model_type=ModelType.STT)


class TestSttStartArgs:
    def test_required_flags(self):
        args = _stt_args()
        assert args[0] == "--model" and "/models/whisper" in args
        assert "--served-model-name" in args and "whisper" in args
        assert "--host" in args and "0.0.0.0" in args
        assert "--port" in args and "8000" in args

    def test_never_injects_task(self):
        """--task 在 vLLM 0.13 起已移除，任何版本都不该注入。"""
        for ver in ("0.34.0", "0.8.5", None):
            assert "--task" not in _stt_args(engine_version=ver), ver

    def test_no_max_model_len(self):
        """Whisper 上下文 448，硬传 8192 会拒启——STT 分支不注入。"""
        assert "--max-model-len" not in _stt_args(max_model_len=8192)

    def test_no_chat_only_flags(self):
        args = _stt_args()
        for flag in (
            "--enable-prompt-tokens-details",
            "--enable-auto-tool-choice",
            "--tool-call-parser",
            "--reasoning-parser",
            "--compilation-config",
            "--max-num-seqs",
        ):
            assert flag not in args, flag

    def test_tp_injects_tensor_parallel_size(self):
        args = _stt_args(tp=2)
        assert "--tensor-parallel-size" in args and "2" in args

    def test_user_extra_args_merged(self):
        inst = _stt_instance()
        args = get_adapter("vllm").assemble_args(inst, Topology(tp=1), None, {"extra_args": ["--enforce-eager"]})
        assert "--enforce-eager" in args


def test_ascend_stt_keeps_bootstrap_command_without_chat_defaults():
    inst = _stt_instance()
    inst.gpu_arch = "cann"
    args = get_adapter("vllm").assemble_args(inst, Topology(tp=1, max_model_len=8192), None, {})
    assert args[:3] == ["vllm", "serve", "/models/whisper"]
    assert "--dtype" in args
    assert "--max-model-len" not in args and "--enable-prompt-tokens-details" not in args
    assert "--max-num-seqs" not in args


def test_stt_uses_scheduled_vram_percent():
    inst = _stt_instance()
    inst.vram_percent = 0.8
    args = get_adapter("vllm").assemble_args(inst, Topology(tp=1), None, {})
    assert args[args.index("--gpu-memory-utilization") + 1] == "0.8"
