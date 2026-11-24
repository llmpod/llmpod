"""rocm 软件栈的适配器接线：设备配置、拓扑硬冲突与架构声明。

设备工厂只有一份实现（``engine/base.py`` 的 ``rocm_device_config``），两个适配器只做
arch 分派——断言集中在此，避免同一份实现在 vLLM / SGLang 的测试里各写一遍、改判据时
漏改一处。拓扑判据（``single_node_topology_conflict``）同样共用，但两适配器的声明不同：
vLLM 已放开 rocm 多机，SGLang 仍按单机拒。
"""

from __future__ import annotations

import pytest

from llmpod.apps.manager.deployment.engine.sglang import SGLangAdapter
from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology
from llmpod.core.exceptions import LLMPodValidationError

ADAPTERS = [VLLMAdapter, SGLangAdapter]


@pytest.mark.parametrize("adapter_cls", ADAPTERS)
def test_rocm_declares_supported_arch(adapter_cls):
    assert "rocm" in adapter_cls.supported_gpu_archs


@pytest.mark.parametrize("adapter_cls", ADAPTERS)
def test_rocm_device_config(adapter_cls):
    """特权 + 计算设备与逐卡渲染节点，不申请 nvidia 设备请求。"""
    dc = adapter_cls.build_device_config(
        InstanceSpec(assigned_gpus=[0, 1], render_nodes=["/dev/dri/renderD129", "/dev/dri/renderD130"]),
        "rocm",
    )
    assert dc.privileged is True
    assert dc.gpus is None  # 不走 nvidia device_requests
    assert dc.runtime is None  # ROCm 不需要专门 docker runtime
    assert "/dev/kfd:/dev/kfd:rwm" in dc.extra_devices
    assert "/dev/dri/renderD129:/dev/dri/renderD129:rwm" in dc.extra_devices
    assert "/dev/dri/renderD130:/dev/dri/renderD130:rwm" in dc.extra_devices


@pytest.mark.parametrize("adapter_cls", ADAPTERS)
def test_rocm_without_render_node_fails_closed(adapter_cls):
    """缺渲染节点信息 → 拒绝部署（等待节点重新上报），不静默降级。"""
    with pytest.raises(LLMPodValidationError, match="渲染节点"):
        adapter_cls.build_device_config(InstanceSpec(assigned_gpus=[0]), "rocm")


def test_vllm_rocm_allows_multinode_and_pp():
    """vLLM 的 rocm 走与 nvidia 同一条 elastic 路径（RCCL 通信）：多机与 pp>1 都不拦。"""
    adapter = VLLMAdapter()

    assert adapter.topology_conflict("rocm", Topology(tp=2, pp=1, nnodes=1)) is None
    assert adapter.topology_conflict("rocm", Topology(tp=1, pp=1, nnodes=2)) is None
    assert adapter.topology_conflict("rocm", Topology(tp=1, pp=2, nnodes=1)) is None


def test_sglang_rocm_rejects_multinode_and_pp():
    """SGLang 的 rocm 只放行单机 tp：多机与 pp>1 都在创建期被拒。"""
    adapter = SGLangAdapter()

    assert adapter.topology_conflict("rocm", Topology(tp=2, pp=1, nnodes=1)) is None
    assert "多机" in (adapter.topology_conflict("rocm", Topology(tp=1, pp=1, nnodes=2)) or "")
    assert "pp" in (adapter.topology_conflict("rocm", Topology(tp=1, pp=2, nnodes=1)) or "")
