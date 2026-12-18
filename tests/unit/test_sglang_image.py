"""SGLang 适配器的文生图（diffusion）能力：与 LLM 共用同一注册引擎。

历史上文生图单开过一个 ``sglang-diffusion`` 引擎，但它本质是同一个 SGLang——
差异只是入口（``sglang serve``）与两个 flag（``--model-type diffusion`` /
``--output-path ""``）。本文件锁定「合并回 sglang 后按 model_type 分叉」的行为。
"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.deployment.engine import get_adapter, registered_engines
from llmpod.apps.manager.deployment.recommend import recommend_engine
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.config.enums import ModelType
from llmpod.config.operations import OPENAI_CHAT, OPENAI_IMAGES_EDITS, OPENAI_IMAGES_GENERATIONS, OPENAI_RESPONSES
from llmpod.core.exceptions import LLMPodValidationError


def _image_instance(
    tp: int = 1,
    port: int = 8000,
    model_path: str = "/models/flux",
    served: str = "flux",
    model_architecture: str | None = None,
) -> InstanceSpec:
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
        model_architecture=model_architecture,
        task="render",  # = SGLangAdapter.task_for("image")
    )


def _image_args(*, engine_version: str | None = None, **kw) -> list[str]:
    return get_adapter("sglang").generate_start_args(
        _image_instance(**kw), Topology(tp=kw.get("tp", 1)), {}, engine_version=engine_version
    )


class TestRegistration:
    def test_diffusion_engine_removed(self):
        assert "sglang-diffusion" not in registered_engines()

    def test_recommend_image_hits_sglang(self):
        """图像默认引擎是 sglang，即便 vllm-omni 也支持 image（vLLM-Omni 仍 alpha，SGLang 有实测镜像）。

        不随注册顺序漂移：recommend_engine 对 image 有固定优先序 (sglang, vllm-omni)。
        """
        assert ModelType.IMAGE in get_adapter("vllm-omni").supported_categories  # vllm-omni 确实也支持
        assert recommend_engine("image") == "sglang"

    def test_other_categories_recommendation_unchanged(self):
        for mt in ("llm", "multimodal", "embedding", "rerank"):
            assert recommend_engine(mt) == "vllm", mt


class TestCapabilities:
    def test_image_category_declared(self):
        a = get_adapter("sglang")
        assert ModelType.IMAGE in a.supported_categories
        a.validate_category(ModelType.IMAGE)  # 不抛

    def test_image_protocols_openai_only(self):
        a = get_adapter("sglang")
        assert a.protocols_for(ModelType.IMAGE) == ["openai"]

    def test_image_task_vocabulary(self):
        a = get_adapter("sglang")
        assert a.task_for(ModelType.IMAGE) == "render"
        assert a.category_for_task("render") == ModelType.IMAGE

    def test_operations_by_category(self):
        """端点 operations 按类别 + 架构派生。图生图能力按 pipeline 任务类型区分；网关不按该声明拦截请求。"""
        a = get_adapter("sglang")
        # 架构未知：保守只给生成，不承诺编辑
        assert a.faces_for("openai", ModelType.IMAGE) == [OPENAI_IMAGES_GENERATIONS]
        # TI2I 架构（diffusers _class_name 形态，与 Model.architecture 存的一致）：生成 + 编辑
        assert a.faces_for("openai", ModelType.IMAGE, architecture="QwenImage21Pipeline") == [
            OPENAI_IMAGES_GENERATIONS,
            OPENAI_IMAGES_EDITS,
        ]
        # T2I 架构：只有生成（收到 edits 上游会 400）
        assert a.faces_for("openai", ModelType.IMAGE, architecture="StableDiffusion3Pipeline") == [OPENAI_IMAGES_GENERATIONS]
        assert a.faces_for("openai", ModelType.LLM) == [OPENAI_CHAT, OPENAI_RESPONSES]


class TestEntrypoints:
    def test_image_uses_cli_serve(self):
        a = get_adapter("sglang")
        assert a.entrypoint_at(None, model_type=ModelType.IMAGE) == ["sglang", "serve"]

    def test_llm_uses_launch_server_module(self):
        a = get_adapter("sglang")
        assert a.entrypoint_at(None, model_type=ModelType.LLM) == ["python3", "-m", "sglang.launch_server"]
        # 不给类别（既有调用）保持 LLM 入口，向后兼容
        assert a.entrypoint_at(None) == ["python3", "-m", "sglang.launch_server"]

    def test_command_prefix_follows_category(self):
        a = get_adapter("sglang")
        assert a.command_prefix_at(ModelType.IMAGE) == ["sglang", "serve"]
        assert a.command_prefix_at(ModelType.LLM) == ["python3", "-m", "sglang.launch_server"]


class TestStartArgs:
    def test_required_image_flags(self):
        args = _image_args()
        assert args[:2] == ["--model-path", "/models/flux"]
        assert args[args.index("--served-model-name") + 1] == "flux"
        assert args[args.index("--port") + 1] == "8000"
        assert args[args.index("--model-type") + 1] == "diffusion"
        assert args[args.index("--output-path") + 1] == ""  # 关闭落盘

    def test_no_chat_engine_flags(self):
        args = _image_args()
        for absent in (
            "--context-length",
            "--is-embedding",
            "--tool-call-parser",
            "--reasoning-parser",
            "--enable-metrics",
            "--mem-fraction-static",
        ):
            assert absent not in args, absent

    def test_tp_size_injected_only_above_one(self):
        """tp>1 时 ``--num-gpus`` 与 ``--tp-size`` 同值同发：diffusion server 的
        ``num_gpus`` 默认 1 且不从 tp 反推，只发 ``--tp-size`` 会被
        ``_validate_parallelism`` 判为不可整除而 ValueError。"""
        assert "--tp-size" not in _image_args(tp=1)
        assert "--num-gpus" not in _image_args(tp=1)
        args = _image_args(tp=2)
        assert args[-4:] == ["--num-gpus", "2", "--tp-size", "2"]

    def test_extra_args_appended(self):
        a = get_adapter("sglang")
        args = a.generate_start_args(
            _image_instance(),
            Topology(tp=1),
            {"extra_args": ["--num-inference-steps", "20"]},
            engine_version=None,
        )
        assert args[-2:] == ["--num-inference-steps", "20"]

    def test_user_cannot_override_image_system_flags(self):
        """图像的系统必控 flag（--model-type/--output-path）免疫用户覆盖。"""
        a = get_adapter("sglang")
        args = a.assemble_args(
            _image_instance(),
            Topology(tp=1),
            None,
            {"extra_args": ["--model-type", "llm", "--output-path", "/tmp/out"]},
        )
        assert args[args.index("--model-type") + 1] == "diffusion"
        assert args[args.index("--output-path") + 1] == ""

    def test_protected_covers_image_hardcoded(self):
        a = get_adapter("sglang")
        assert {"--model-type", "--output-path"} <= set(a.protected_flags)

    def test_image_has_no_kv_estimate(self):
        """diffusion 不维护自回归 KV 池：同权重同上下文下 KV 估算为 0，
        否则按 LLM 启发式（权重 × 10%）会虚报一整块显存。"""
        from types import SimpleNamespace

        a = get_adapter("sglang")
        img = SimpleNamespace(size_gb=20.0, model_type=ModelType.IMAGE)
        llm = SimpleNamespace(size_gb=20.0, model_type=ModelType.LLM)
        assert a.kv_gb_for(img, None, context_size=8192) == 0.0
        assert a.kv_gb_for(llm, None, context_size=8192) > 0.0

    def test_health_check_path(self):
        path, predicate = get_adapter("sglang").health_check()
        assert path == "/health"
        assert predicate(type("R", (), {"status_code": 200})()) is True


class TestModelIdInjection:
    """按模型架构补 ``--model-id``：目录名被 slugify（点号变横杠）后 sglang 靠路径认不出
    模型，显式给注册短名绕过路径匹配。只有收录过的架构才补，查不到退回自动探测。"""

    def test_ti2i_architecture_gets_model_id(self):
        args = _image_args(model_architecture="QwenImage21Pipeline")
        i = args.index("--model-id")
        assert args[i + 1] == "qwen-image-2.1"

    def test_t2i_architecture_gets_borrowed_id(self):
        """SD3.5 turbo 也走 StableDiffusion3Pipeline：注册表无 turbo 变体，借同架构基础 id。"""
        args = _image_args(model_architecture="StableDiffusion3Pipeline")
        i = args.index("--model-id")
        assert args[i + 1] == "stable-diffusion-3.5-large"

    def test_unknown_architecture_gets_no_model_id(self):
        """未收录的架构不补（保持 sglang 自动探测），不因收录缺口把部署搞挂。"""
        assert "--model-id" not in _image_args(model_architecture="SomeUnknownPipeline")
        assert "--model-id" not in _image_args(model_architecture=None)

    def test_architecture_match_is_case_insensitive(self):
        assert "--model-id" in _image_args(model_architecture="qwenimage21pipeline")

    def test_adapter_value_wins_over_user_extra(self):
        """模型身份由元数据决定：架构命中时用户手填的 --model-id 被 base 优先语义丢弃。"""
        a = get_adapter("sglang")
        args = a.assemble_args(
            _image_instance(model_architecture="QwenImage21Pipeline"),
            Topology(tp=1),
            None,
            {"extra_args": ["--model-id", "user-guess"]},
        )
        i = args.index("--model-id")
        assert args[i + 1] == "qwen-image-2.1"

    def test_user_extra_survives_when_architecture_unknown(self):
        """架构未收录时用户手填的 --model-id 保留（这是退回自动探测之外的唯一退路）。"""
        a = get_adapter("sglang")
        args = a.assemble_args(
            _image_instance(model_architecture=None),
            Topology(tp=1),
            None,
            {"extra_args": ["--model-id", "user-guess"]},
        )
        i = args.index("--model-id")
        assert args[i + 1] == "user-guess"


class TestVersionGate:
    """文生图所需 flag 集合的最早版本是 0.5.18（--served-model-name 的分界）。"""

    def test_older_version_rejected_at_assembly(self):
        with pytest.raises(LLMPodValidationError, match="0.5.18"):
            _image_args(engine_version="0.5.17")

    def test_boundary_and_newer_accepted(self):
        for v in ("0.5.18", "0.5.20", "0.5.23"):
            assert "--model-type" in _image_args(engine_version=v), v

    def test_unknown_version_not_gated(self):
        # 版本未知/未收录不门控——缺数据不卡（与 --pp-size 的既有姿态一致）
        assert "--model-type" in _image_args(engine_version=None)

    def test_llm_path_unaffected_by_gate(self):
        a = get_adapter("sglang")
        inst = InstanceSpec(model_path="/models/Qwen", served_model_name="qwen", port=8000, nnodes=1)
        args = a.generate_start_args(inst, Topology(tp=1), {}, engine_version="0.5.17")
        assert "--model-path" in args


class TestTopology:
    def test_image_multinode_supported(self):
        a = get_adapter("sglang")
        assert a.supports_multinode_at(None, model_type=ModelType.IMAGE) is True
        assert a.supports_multinode_at(None, model_type=ModelType.LLM) is True

    def test_image_multinode_args(self):
        """图像多机：--num-gpus 是跨全部节点总卡数（tp×pp），其余三件套与 LLM 同款。"""
        a = get_adapter("sglang")
        inst = _image_instance(tp=2)
        inst.nnodes = 2
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.generate_start_args(inst, Topology(tp=2, nnodes=2), {}, engine_version="0.5.23")
        assert args[args.index("--num-gpus") + 1] == "2"
        assert args[args.index("--tp-size") + 1] == "2"
        assert args[args.index("--nnodes") + 1] == "2"
        assert args[args.index("--node-rank") + 1] == "0"
        assert args[args.index("--dist-init-addr") + 1] == "10.0.0.1:29501"

    def test_image_multinode_worker_rank(self):
        a = get_adapter("sglang")
        inst = _image_instance(tp=2)
        inst.nnodes = 2
        inst.node_rank = 1
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.generate_start_args(inst, Topology(tp=2, nnodes=2), {}, engine_version="0.5.23")
        assert args[args.index("--node-rank") + 1] == "1"
        assert "--headless" not in args  # SGLang 无 --headless，worker 由引擎按 rank 决定不起 HTTP

    def test_image_pp_size_and_total_gpus(self):
        """pp>1 发 --pp-size，且 --num-gpus 为 tp×pp（上游总卡数口径）。"""
        a = get_adapter("sglang")
        inst = _image_instance(tp=2)
        inst.pp = 2
        args = a.generate_start_args(inst, Topology(tp=2, pp=2), {}, engine_version="0.5.23")
        assert args[args.index("--pp-size") + 1] == "2"
        assert args[args.index("--num-gpus") + 1] == "4"
        assert args[args.index("--tp-size") + 1] == "2"

    def test_pp_validated_for_image(self):
        get_adapter("sglang").validate_parallel(Topology(tp=1, pp=2), model_type=ModelType.IMAGE)

    def test_image_parallel_words(self):
        a = get_adapter("sglang")
        assert a.supported_parallel_at(None, model_type=ModelType.IMAGE) == ["tp", "pp"]
        assert a.supported_parallel_at(None, model_type=ModelType.LLM) == ["tp", "pp"]

    def test_image_multinode_expand_accepts(self):
        a = get_adapter("sglang")
        assert len(a.expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.IMAGE)) == 2
        # LLM 不误伤
        assert a.expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.LLM)

    def test_image_multinode_invalid_division_rejected(self):
        """跨机整除沿用 SGLang 现有 stage 规则：pp=1 时等效 tp % nnodes == 0。"""
        a = get_adapter("sglang")
        with pytest.raises(LLMPodValidationError):
            a.expand_topology(Topology(tp=2, nnodes=3), model_type=ModelType.IMAGE)

    def test_image_multinode_pp_stage_rule(self):
        """SGLang stage 分区规则保持生效：pp 整除 nnodes 合法；tp=2/pp=3/nnodes=2 虽总卡数整除仍拒。"""
        a = get_adapter("sglang")
        assert len(a.expand_topology(Topology(tp=1, pp=2, nnodes=2), model_type=ModelType.IMAGE)) == 2
        with pytest.raises(LLMPodValidationError):
            a.expand_topology(Topology(tp=2, pp=3, nnodes=2), model_type=ModelType.IMAGE)

    def test_image_multinode_command_template_round_trip(self):
        """多机图像完整命令模板含多机占位符，渲染后仍能拆回 ``sglang serve``。"""
        from llmpod.apps.manager.deployment.command import render_command_template

        a = get_adapter("sglang")
        inst = _image_instance(tp=2)
        inst.nnodes = 2
        inst.master_addr = "10.0.0.1"
        inst.master_port = 29501
        args = a.generate_start_args(inst, Topology(tp=2, nnodes=2), {}, engine_version="0.5.23")
        template = a.command_template(a.command_prefix_at(ModelType.IMAGE) + args, inst)
        assert "{nnodes}" in template and "{node_rank}" in template and "{master_addr}:{master_port}" in template
        inst.node_rank = 1
        rendered = render_command_template(template, inst, a)
        entry, tokens = a.command_run_argv(rendered, "nvidia", model_type=ModelType.IMAGE)
        assert entry == ["sglang", "serve"]
        assert tokens[tokens.index("--node-rank") + 1] == "1"

    def test_image_pp_command_template_round_trip(self):
        """pp>1 时 --num-gpus 占位符要回显出总卡数 tp×pp，不能丢成 tp。"""
        from llmpod.apps.manager.deployment.command import render_command_template

        a = get_adapter("sglang")
        inst = _image_instance(tp=2)
        inst.pp = 2
        args = a.generate_start_args(inst, Topology(tp=2, pp=2), {}, engine_version="0.5.23")
        template = a.command_template(a.command_prefix_at(ModelType.IMAGE) + args, inst)
        assert "--num-gpus {total_gpus}" in template
        rendered = render_command_template(template, inst, a)
        entry, tokens = a.command_run_argv(rendered, "nvidia", model_type=ModelType.IMAGE)
        assert entry == ["sglang", "serve"]
        assert tokens[tokens.index("--num-gpus") + 1] == "4"


class TestCommandTemplateRoundTrip:
    """模板 → 回传 → 拆分 的闭合：图像命令必须认得出 ``sglang serve`` 前缀。"""

    def test_image_template_splits_back(self):
        from llmpod.apps.manager.deployment.command import render_command_template

        a = get_adapter("sglang")
        inst = _image_instance()
        prefix = a.command_prefix_at(ModelType.IMAGE)
        assert prefix == a.entrypoint_at(None, model_type=ModelType.IMAGE)

        tokens = prefix + a.generate_start_args(inst, Topology(tp=1), {})
        template = a.command_template(tokens, inst)
        assert template.startswith("sglang serve")

        rendered = render_command_template(template, inst, a)
        entry, args = a.command_run_argv(rendered, "nvidia", model_type=ModelType.IMAGE)
        assert entry == ["sglang", "serve"]
        assert "--model-type" in args and "diffusion" in args
        assert "sglang" not in args

    def test_llm_template_splits_back(self):
        from llmpod.apps.manager.deployment.command import render_command_template

        a = get_adapter("sglang")
        inst = InstanceSpec(model_path="/models/Qwen", served_model_name="qwen", port=8000, nnodes=1)
        prefix = a.command_prefix_at(ModelType.LLM)
        tokens = prefix + a.generate_start_args(inst, Topology(tp=1), {})
        rendered = render_command_template(a.command_template(tokens, inst), inst, a)
        entry, args = a.command_run_argv(rendered, "nvidia", model_type=ModelType.LLM)
        assert entry == ["python3", "-m", "sglang.launch_server"]
        assert "--model-type" not in args
