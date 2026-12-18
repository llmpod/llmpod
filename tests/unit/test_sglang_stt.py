"""SGLang 适配器的语音识别（STT）能力：与 LLM 共用同一镜像与模块入口。

SGLang 主库把 ASR 模型当普通 LLM 服务（内置后端只有 llm/diffusion，
``/v1/audio/transcriptions`` 自 0.5.10 起），故不需要 ``--model-type``。
本文件锁定：类别放行、只声明转写面（无 TTS）、启动参数只带最小骨架、
版本门（0.5.10）与 tp/pp/多机的拓扑口径。

TTS（文生音）不在 SGLang 主包里，需独立 sglang-omni 镜像；当前上游镜像跑不通，
平台暂不宣称支持，故本文件不覆盖。
"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.recommend import recommend_engine
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import OPENAI_AUDIO_TRANSCRIPTIONS, OPENAI_AUDIO_SPEECH
from llmpod.core.exceptions import LLMPodValidationError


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
        task="transcription",  # = SGLangAdapter.task_for("stt")
    )


def _stt_args(*, engine_version: str | None = "0.5.23", extra_args: list[str] | None = None, **kw) -> list[str]:
    params = {"extra_args": extra_args} if extra_args else {}
    return get_adapter("sglang").generate_start_args(
        _stt_instance(**kw), Topology(tp=kw.get("tp", 1)), params, engine_version=engine_version
    )


class TestCapabilities:
    def test_stt_category_declared(self):
        a = get_adapter("sglang")
        assert ModelType.STT in a.supported_categories
        a.validate_category(ModelType.STT)  # 不抛

    def test_stt_operation_declared_without_tts(self):
        """只声明转写面：SGLang 主库没有 /v1/audio/speech（TTS 在独立 sglang-omni 包）。"""
        a = get_adapter("sglang")
        assert a.faces_for("openai", ModelType.STT) == [OPENAI_AUDIO_TRANSCRIPTIONS]
        assert OPENAI_AUDIO_SPEECH not in a.supported_operations

    def test_stt_protocols_openai_only(self):
        assert get_adapter("sglang").protocols_for(ModelType.STT) == ["openai"]

    def test_stt_task_vocabulary(self):
        a = get_adapter("sglang")
        assert a.task_for(ModelType.STT) == "transcription"
        assert a.category_for_task("transcription") == ModelType.STT

    def test_stt_still_recommends_vllm(self):
        """SGLang 音频未实测，默认推荐仍取注册顺序在前的 vLLM。"""
        assert recommend_engine("stt") == "vllm"

    def test_stt_parallel_vocabulary_tp_pp(self):
        assert get_adapter("sglang").supported_parallel_at("0.5.23", model_type=ModelType.STT) == ["tp", "pp"]

    def test_stt_multinode_supported(self):
        assert get_adapter("sglang").supports_multinode_for(ModelType.STT) is True

    def test_stt_uses_llm_entrypoint(self):
        """转写在 llm 后端上，入口仍是 launch_server 模块（不是 sglang serve 子命令）。"""
        a = get_adapter("sglang")
        assert a.entrypoint_at("0.5.23", model_type=ModelType.STT) == a.command_prefix_at(ModelType.STT)


class TestSttStartArgs:
    def test_required_flags(self):
        args = _stt_args()
        assert args[:2] == ["--model-path", "/models/whisper"]
        assert args[args.index("--served-model-name") + 1] == "whisper"
        assert args[args.index("--host") + 1] == "0.0.0.0"
        assert args[args.index("--port") + 1] == "8000"

    def test_injects_memory_fraction_and_metrics(self):
        """两个 flag 在 llm 后台上都合法：账本预留与实例监控依赖它们。"""
        args = _stt_args()
        assert "--mem-fraction-static" in args
        assert "--enable-metrics" in args

    def test_no_chat_side_flags(self):
        args = _stt_args()
        for absent in (
            "--context-length",
            "--is-embedding",
            "--tool-call-parser",
            "--reasoning-parser",
            "--model-type",
            "--output-path",
        ):
            assert absent not in args, absent

    def test_tp_size_injected_only_above_one(self):
        assert "--tp-size" not in _stt_args(tp=1)
        args = _stt_args(tp=2)
        assert args[args.index("--tp-size") + 1] == "2"

    def test_pp_size_injected(self):
        inst = _stt_instance()
        inst.pp = 2
        args = get_adapter("sglang").generate_start_args(inst, Topology(tp=1, pp=2), {}, engine_version="0.5.23")
        assert "--pp-size" in args and "2" in args

    def test_multinode_args(self):
        a = get_adapter("sglang")
        inst = _stt_instance(tp=2)
        inst.nnodes = 2
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.generate_start_args(inst, Topology(tp=2, nnodes=2), {}, engine_version="0.5.23")
        assert args[args.index("--nnodes") + 1] == "2"
        assert args[args.index("--node-rank") + 1] == "0"
        assert args[args.index("--dist-init-addr") + 1] == "10.0.0.1:29501"
        assert args[args.index("--tp-size") + 1] == "2"

    def test_multinode_structure_expand_accepts(self):
        insts = get_adapter("sglang").expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.STT)
        assert len(insts) == 2

    def test_pp_validated_for_stt(self):
        get_adapter("sglang").validate_parallel(Topology(tp=1, pp=2), model_type=ModelType.STT)

    def test_extra_args_appended(self):
        args = _stt_args(extra_args=["--dtype", "half"])
        assert args[-2:] == ["--dtype", "half"]

    def test_user_cannot_override_system_flags(self):
        a = get_adapter("sglang")
        args = a.assemble_args(_stt_instance(), Topology(tp=1), None, {"extra_args": ["--model-path", "/evil"]})
        assert args[args.index("--model-path") + 1] == "/models/whisper"


class TestVersionGate:
    """转写端点自 0.5.10 起（v0.5.9 tag 实测无该路由）。"""

    def test_older_version_rejected_at_assembly(self):
        with pytest.raises(LLMPodValidationError, match="0.5.10"):
            _stt_args(engine_version="0.5.9")

    def test_boundary_and_newer_accepted(self):
        for v in ("0.5.10", "0.5.19", "0.5.23"):
            assert "--model-path" in _stt_args(engine_version=v), v

    def test_unknown_version_not_gated(self):
        assert "--model-path" in _stt_args(engine_version=None)

    def test_llm_path_unaffected_by_gate(self):
        a = get_adapter("sglang")
        inst = InstanceSpec(model_path="/models/Qwen", served_model_name="qwen", port=8000, nnodes=1)
        assert "--model-path" in a.generate_start_args(inst, Topology(tp=1), {}, engine_version="0.5.9")
