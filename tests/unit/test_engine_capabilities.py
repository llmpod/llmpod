"""引擎能力声明（适配器为唯一定义处，通用层不写引擎名/格式字面量）。

覆盖 ``supports_cpu_lane``（CPU / 内存部署准入）与 ``offload_gpu_archs``（offload 评估
计入显存的卡架构）——路由准入、部署形态求解、预检分支都消费这两个能力。
"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.deployment.engine.llamacpp import LlamaCppAdapter
from llmpod.apps.manager.deployment.engine.sglang import SGLangAdapter
from llmpod.apps.manager.deployment.engine import display_name, get_adapter, registered_engines
from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter


def test_cpu_lane_capability_by_engine():
    """llama.cpp 声明 cpu 软件栈 → 支持 CPU 部署；vLLM/SGLang 不支持。"""
    assert LlamaCppAdapter.supports_cpu_lane() is True
    assert VLLMAdapter.supports_cpu_lane() is False
    assert SGLangAdapter.supports_cpu_lane() is False


def test_offload_gpu_archs_excludes_cpu_pseudo_arch():
    """offload 评估只累加引擎真能用的卡架构（cpu 是部署标记，不是卡）。"""
    assert LlamaCppAdapter.offload_gpu_archs() == ["nvidia"]
    assert "cpu" not in VLLMAdapter.offload_gpu_archs()
    assert "cpu" not in SGLangAdapter.offload_gpu_archs()


def test_multinode_capability_by_engine():
    """llama.cpp 单机引擎（无 rendezvous/集合通信）→ 多机恒拒；vLLM/SGLang 支持。
    声明管前端禁用控件（inspect/engines 端点回显），validate_cross_node 兜底硬拒。"""
    assert LlamaCppAdapter.supports_multinode is False
    assert VLLMAdapter.supports_multinode is True
    assert SGLangAdapter.supports_multinode is True


def test_base_hook_rejects_single_node_engine():
    """未声明多机的引擎被 validate_topology 的 choke point 拒（声明即全部——引擎
    不需要再覆写钩子自带拒绝路径）。llama.cpp 走同一判定。"""
    from llmpod.apps.manager.deployment.engine.base import EngineAdapter
    from llmpod.apps.manager.deployment.schemas import Topology as Topology_
    from llmpod.apps.manager.deployment.scheduler.topology import validate_topology
    from llmpod.core.exceptions import LLMPodValidationError

    class NoDeclare(EngineAdapter):
        def generate_start_args(self, instance, topology, engine_params, **kw):  # 抽象方法占位
            return []

    with pytest.raises(LLMPodValidationError, match="不支持多机部署"):
        validate_topology(Topology_(tp=2, nnodes=2), adapter=NoDeclare())


# ---- 架构闸门：可调度架构序（本拓扑服务得了 + 池内确有匹配镜像）----


class _Card:
    """任意带 uuid/node_id/arch/name/driver_version/status 的池对象（调度候选的最小形状）。"""

    def __init__(
        self,
        uuid,
        arch="nvidia",
        name="NVIDIA GeForce RTX 2080 Ti",
        driver_version="595.84",
        status="online",
        render_node=None,
    ):
        self.uuid = uuid
        self.node_id = "n1"
        self.index = 0
        self.arch = arch
        self.name = name
        self.driver_version = driver_version
        self.status = status
        # AMD 卡的渲染节点：缺渲染节点的 rocm 卡会被架构闸门判为不可用（与预检同判据）
        self.render_node = render_node


def test_arch_order_drops_arch_without_image():
    """池里只有没镜像的架构 → 该架构不进回落序（留着会让副本落到跑不起来的卡上）。"""
    pool = [_Card("c1", arch="cann", name="310P3", driver_version="25.2.3")]
    # 0.20.0 在 catalog 里没有 310P 条目；0.23.0 的 310P 条目已下线（空 triton 目录），
    # 只剩 0.30.0 可用
    assert get_adapter("vllm").schedulable_archs(gpu_pool=pool, engine_version="0.20.0") == []
    assert get_adapter("vllm").schedulable_archs(gpu_pool=pool, engine_version="0.30.0") == ["cann"]


def test_arch_order_drops_topology_incompatible_arch():
    """vllm 的 cann 不支持 pp>1 → 回落序里剔掉（nvidia 仍在）。"""
    pool = [
        _Card("g1", arch="nvidia"),
        _Card("c1", arch="cann", name="310P3", driver_version="25.2.3"),
    ]
    from llmpod.apps.manager.deployment.schemas import Topology

    assert get_adapter("vllm").schedulable_archs(Topology(tp=1, pp=1), gpu_pool=pool, engine_version="0.30.0") == [
        "nvidia",
        "cann",
    ]
    assert get_adapter("vllm").schedulable_archs(Topology(tp=1, pp=2), gpu_pool=pool, engine_version="0.30.0") == [
        "nvidia"
    ]
    # cann-only + pp>1 → 一个候选都不剩（上层据此在创建期拒，而不是回落默认架构）
    assert (
        get_adapter("vllm").schedulable_archs(
            Topology(tp=1, pp=2),
            gpu_pool=[_Card("c1", arch="cann", name="310P3", driver_version="25.2.3")],
            engine_version="0.30.0",
        )
        == []
    )


def test_pinned_image_never_falls_back_across_arch():
    """用户固定镜像时不跨架构回落：catalog 无从判断该镜像能在哪些架构上跑。"""
    pool = [_Card("g1", arch="nvidia"), _Card("c1", arch="cann", name="310P3", driver_version="25.2.3")]
    order = get_adapter("vllm").schedulable_archs(
        gpu_pool=pool, engine_version="0.23.0", explicit_image="my/cuda-vllm:v1"
    )
    assert order == ["nvidia"]


def test_pinned_image_keeps_existing_deployment_arch():
    """已有部署的扩容：固定镜像 + ``must_include``=本部署 arch → 只留那个 arch。

    「只留默认架构」是为建部署写的（catalog 判不出这个镜像能跑哪些架构）；套到扩容上会让
    固定 cann 镜像的部署拿 nvidia 去 NPU 池里找卡，永远扩不了容。
    """
    pool = [_Card("g1", arch="nvidia"), _Card("c1", arch="cann", name="310P3", driver_version="25.2.3")]
    order = get_adapter("vllm").schedulable_archs(
        gpu_pool=pool, engine_version="0.23.0", explicit_image="my/ascend:v1", must_include="cann"
    )
    assert order == ["cann"]


def test_pinned_image_ignores_must_include_without_image():
    """没固定镜像时 must_include 不参与——回落序仍由「池里确有匹配镜像的卡」决定。"""
    pool = [_Card("g1", arch="nvidia"), _Card("c1", arch="cann", name="310P3", driver_version="25.2.3")]
    order = get_adapter("vllm").schedulable_archs(gpu_pool=pool, engine_version="0.30.0", must_include="cann")
    assert order == ["nvidia", "cann"]


def test_topology_conflict_reason_is_engine_owned():
    """拓扑冲突的人读原因由适配器出（手选路径据此在创建期拒）。"""
    from llmpod.apps.manager.deployment.schemas import Topology

    ad = get_adapter("vllm")
    assert ad.topology_conflict("cann", Topology(tp=1, pp=2)) == "Ascend(cann) 暂不支持流水线并行（pp>1）"
    assert ad.topology_conflict("cann", Topology(tp=1, pp=1)) is None
    assert (
        ad.topology_conflict("cann", Topology(tp=4, pp=1, nnodes=2))
        == "Ascend(cann) 暂不支持多机部署（多机启动参数未组装）"
    )
    assert ad.topology_conflict("nvidia", Topology(tp=1, pp=2, nnodes=2)) is None


def test_arch_order_drops_rocm_cards_missing_render_node():
    """AMD 卡缺渲染节点 → 整架构不进回落序（与预检灰化同判据）。

    这条行为是「提前灰化」的连带后果：调度侧看不到可用 rocm 卡，副本会落到别的
    架构或直接报放不下，而不是等容器阶段 fail-closed。
    """
    from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter

    adapter = VLLMAdapter()
    without = [_Card("a1", arch="rocm", name="AMD Radeon AI PRO R9700", driver_version=None)]
    assert "rocm" not in adapter.schedulable_archs(gpu_pool=without)

    with_rn = [
        _Card(
            "a1",
            arch="rocm",
            name="AMD Radeon AI PRO R9700",
            driver_version=None,
            render_node="/dev/dri/renderD129",
        )
    ]
    assert "rocm" in adapter.schedulable_archs(gpu_pool=with_rn)


def test_display_name_uses_brand_spelling():
    """展示名用品牌正字法（vLLM/SGLang/llama.cpp/MindIE），不再走 capitalize。"""
    assert display_name("vllm") == "vLLM"
    assert display_name("sglang") == "SGLang"
    assert display_name("llamacpp") == "llama.cpp"
    assert display_name("mindie") == "MindIE"


def test_display_name_falls_back_to_raw_value():
    """未注册/历史值原样返回，不凭空造大小写。"""
    assert display_name("external") == "external"
    assert display_name("foo") == "foo"


def test_every_registered_engine_has_display_name():
    """新增引擎必须同步配展示名，防漏配回退成小写机器值。"""
    missing = [e for e in registered_engines() if display_name(e) == e]
    assert missing == []


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
@pytest.mark.parametrize("shape", [{"pp": 2}, {"nnodes": 2}])
def test_transcription_parallel_limits_match_launch(engine, shape):
    from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology

    adapter = get_adapter(engine)
    inst = InstanceSpec(task=adapter.task_for("stt"), tp=2, **shape)
    assert adapter.supported_parallel_at(None, model_type="stt") == ["tp", "pp"]
    assert adapter.supports_multinode_at(None, model_type="stt")
    assert adapter.generate_start_args(inst, Topology(tp=2, **shape), {})


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
def test_stt_category_declared(engine):
    from llmpod.config.enums import ModelType

    a = get_adapter(engine)
    assert ModelType.STT in a.supported_categories
    a.validate_category(ModelType.STT)


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
def test_stt_task_vocabulary(engine):
    from llmpod.config.enums import ModelType

    a = get_adapter(engine)
    assert a.task_for(ModelType.STT) == "transcription"
    assert a.category_for_task("transcription") == ModelType.STT


def test_stt_recommends_vllm():
    from llmpod.apps.manager.deployment.recommend import recommend_engine

    assert recommend_engine("stt") == "vllm"


@pytest.mark.parametrize(("engine", "version"), [("vllm", "0.34.0"), ("sglang", "0.5.23")])
def test_stt_parallel_and_multinode_declared(engine, version):
    from llmpod.config.enums import ModelType

    a = get_adapter(engine)
    assert a.supported_parallel_at(version, model_type=ModelType.STT) == ["tp", "pp"]
    assert a.supports_multinode_for(ModelType.STT) is True
    assert a.supports_multinode_at(version, model_type=ModelType.STT) is True


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
def test_stt_expand_topology_and_validate_parallel(engine):
    from llmpod.apps.manager.deployment.schemas import Topology
    from llmpod.config.enums import ModelType

    a = get_adapter(engine)
    assert len(a.expand_topology(Topology(tp=2, nnodes=2), model_type=ModelType.STT)) == 2
    a.validate_parallel(Topology(tp=1, pp=2), model_type=ModelType.STT)


def test_sglang_image_parallel_limits_match_launch():
    """图像（diffusion）已声明多机与 pp：能力回显与组装参数一致。"""
    from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology

    adapter = get_adapter("sglang")
    assert adapter.supported_parallel_at(None, model_type="image") == ["tp", "pp"]
    assert adapter.supports_multinode_at(None, model_type="image")
    inst = InstanceSpec(task=adapter.task_for("image"), tp=2, pp=2, nnodes=2, master_addr="10.0.0.1", master_port=5001)
    args = adapter.generate_start_args(inst, Topology(tp=2, pp=2, nnodes=2), {})
    assert args[args.index("--num-gpus") + 1] == "4"
    assert args[args.index("--nnodes") + 1] == "2"
    assert args[args.index("--dist-init-addr") + 1] == "10.0.0.1:5001"


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
def test_stt_pp_architecture_rejection_not_exempted(engine):
    """STT 类别豁免只跳过类别级拒绝：架构级拒绝（无跨层通道的架构）仍然生效。"""
    from llmpod.apps.manager.deployment.schemas import Topology
    from llmpod.core.exceptions import LLMPodValidationError

    with pytest.raises(LLMPodValidationError, match="架构"):
        get_adapter(engine).validate_parallel(
            Topology(tp=1, pp=2),
            architecture="WhisperForAudioClassification",
            model_type="stt",
        )


def test_category_cannot_enable_pp_missing_from_version():
    adapter = get_adapter("sglang")
    assert adapter.supported_parallel_at("0.4.2", model_type="llm") == ["tp"]
    assert adapter.supported_parallel_at("0.5.23", model_type="image") == ["tp", "pp"]
    assert adapter.supported_parallel_at("0.5.23", model_type="llm") == ["tp", "pp"]
