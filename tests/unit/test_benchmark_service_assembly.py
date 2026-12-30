"""基准测试服务层：模型快照装配（纯函数，不碰数据库）。"""

from __future__ import annotations

from types import SimpleNamespace

from llmpod.apps.manager.benchmark.contract import BenchmarkModelSnapshot
from llmpod.apps.manager.benchmark import benchmark_service as svc


def _route(**overrides):
    fields = dict(
        id=42,
        name="qwen-plus",
        model_type="llm",
        description="一个文本模型",
        tags=["思考"],
        context_length=32768,
        failover_enabled=True,
        failover_max_retries=2,
    )
    return SimpleNamespace(**{**fields, **overrides})


def _binding(endpoint_id: int, *, enabled: bool = True, weight: int = 1, priority: int = 0, route_id: int = 42):
    return SimpleNamespace(
        endpoint_id=endpoint_id, enabled=enabled, weight=weight, priority=priority, route_id=route_id
    )


def _endpoint(endpoint_id: int, **overrides):
    fields = dict(
        id=endpoint_id,
        deployment_id=None,
        name=f"端点 {endpoint_id}",
        protocol="openai",
        engine_type="external",
        served_model="gpt-4o",
        provider_name="OpenAI",
        context_window=128_000,
        operations=[],
        capabilities=["工具调用"],
        enabled=True,
        health_status="healthy",
    )
    endpoint = SimpleNamespace(**{**fields, **overrides})
    # upstream_type 在 ORM 上是 property，替身用 lambda 表达同样的判定
    endpoint.upstream_type = "local" if endpoint.deployment_id else "external"
    return endpoint


def _deployment(deployment_id: str, **overrides):
    fields = dict(
        deployment_id=deployment_id,
        cluster_id=3,
        name="qwen-部署",
        model_id=7,
        engine="vllm",
        status="running",
        spec={"topology": {"max_model_len": 8192}, "image": "llmpod/vllm", "image_tag": "0.34.0"},
    )
    return SimpleNamespace(**{**fields, **overrides})


def _replica(deployment_id: str, seq: int, status: str = "serving"):
    return SimpleNamespace(deployment_id=deployment_id, seq=seq, status=status)


def _engine(replica_id: str, *, tp: int = 1, pp: int = 1, ep: int = 1):
    return SimpleNamespace(replica_id=replica_id, role="full", tp=tp, pp=pp, ep=ep, nnodes=1, status="ready")


def _gpu(uuid: str, *, name: str = "NVIDIA GeForce RTX 4090", vram: float = 24.0, node_id: str = "node-a"):
    return SimpleNamespace(uuid=uuid, name=name, total_vram_gb=vram, node_id=node_id)


def _assignment(deployment_id: str, gpu_uuid: str, allocated: float = 21.0):
    return SimpleNamespace(deployment_id=deployment_id, gpu_uuid=gpu_uuid, allocated_vram_gb=allocated)


def _node(node_id: str, hostname: str):
    return SimpleNamespace(id=node_id, hostname=hostname)


def _assemble(route=None, bindings=(), endpoints=(), **kwargs):
    """装配的便捷入口：各表默认为空，按需覆盖。"""
    return svc.assemble_model_snapshot(
        route or _route(),
        list(bindings),
        {e.id: e for e in endpoints},
        kwargs.get("deployments", {}),
        kwargs.get("replicas_by_deployment", {}),
        kwargs.get("engines_by_deployment", {}),
        kwargs.get("assignments_by_deployment", {}),
        kwargs.get("gpus_by_uuid", {}),
        kwargs.get("nodes_by_id", {}),
        kwargs.get("cluster_names", {}),
        kwargs.get("models_by_id", {}),
    )


class TestExternalModel:
    def test_single_external_endpoint(self):
        snapshot = _assemble(bindings=[_binding(1)], endpoints=[_endpoint(1)])
        assert isinstance(snapshot, BenchmarkModelSnapshot)
        assert snapshot.source == "external"
        assert snapshot.route_id == 42 and snapshot.name == "qwen-plus"
        assert snapshot.deployments == []
        binding = snapshot.bindings[0]
        assert binding.benchmarkable is True
        assert binding.provider_name == "OpenAI"
        assert binding.served_model == "gpt-4o"
        assert binding.capabilities == ["工具调用"]

    def test_context_takes_route_and_endpoint_minimum(self):
        """可信上限取发布配置与各端点登记值中的最小者。"""
        endpoints = [_endpoint(1, context_window=128_000), _endpoint(2, context_window=16_000)]
        snapshot = _assemble(bindings=[_binding(1), _binding(2)], endpoints=endpoints)
        assert snapshot.executable_context == 16_000
        assert snapshot.context_source == "发布配置与端点登记"

    def test_unregistered_everywhere(self):
        snapshot = _assemble(
            route=_route(context_length=None),
            bindings=[_binding(1)],
            endpoints=[_endpoint(1, context_window=None)],
        )
        assert snapshot.executable_context is None
        assert snapshot.context_source == "未登记"


class TestBenchmarkable:
    def test_anthropic_endpoint_is_not_benchmarkable(self):
        """首版只压 openai 协议：anthropic 端点照实列出，但标记不可打。"""
        snapshot = _assemble(bindings=[_binding(1)], endpoints=[_endpoint(1, protocol="anthropic")])
        assert snapshot.bindings[0].benchmarkable is False
        assert snapshot.bindings[0].protocol == "anthropic"

    def test_disabled_binding(self):
        snapshot = _assemble(bindings=[_binding(1, enabled=False)], endpoints=[_endpoint(1)])
        assert snapshot.bindings[0].benchmarkable is False
        assert snapshot.bindings[0].binding_enabled is False

    def test_disabled_endpoint(self):
        snapshot = _assemble(bindings=[_binding(1)], endpoints=[_endpoint(1, enabled=False)])
        assert snapshot.bindings[0].benchmarkable is False
        assert snapshot.bindings[0].endpoint_enabled is False

    def test_non_benchmarkable_endpoints_do_not_limit_context(self):
        """不可打的端点不参与上下文上限——它的上下文与本次测试无关。"""
        endpoints = [_endpoint(1, context_window=64_000), _endpoint(2, context_window=1000, enabled=False)]
        snapshot = _assemble(
            route=_route(context_length=None), bindings=[_binding(1), _binding(2)], endpoints=endpoints
        )
        assert snapshot.executable_context == 64_000


class TestLocalDeploymentCard:
    def test_card_aggregates_deployment_level_resources(self):
        """节点的 GPU 数、显存按**部署**统计（GPU 分配表按部署记，不是按副本）。"""
        deployments = {"dep-1": _deployment("dep-1")}
        replicas = {"dep-1": [_replica("dep-1", 0), _replica("dep-1", 1), _replica("dep-1", 2, status="down")]}
        engines = {"dep-1": [_engine("r0", tp=2), _engine("r1", tp=2), _engine("r2", tp=2)]}
        assignments = {
            "dep-1": [
                _assignment("dep-1", "gpu-0"),
                _assignment("dep-1", "gpu-1"),
                _assignment("dep-1", "gpu-2"),
                _assignment("dep-1", "gpu-3"),
            ]
        }
        gpus = {
            "gpu-0": _gpu("gpu-0", node_id="node-a"),
            "gpu-1": _gpu("gpu-1", node_id="node-a"),
            "gpu-2": _gpu("gpu-2", node_id="node-b"),
            "gpu-3": _gpu("gpu-3", node_id="node-b"),
        }
        nodes = {"node-a": _node("node-a", "gpu-host-1"), "node-b": _node("node-b", "gpu-host-2")}
        models = {7: SimpleNamespace(quantization="fp8", format="safetensors", size_gb=38.5, max_context=131072)}
        snapshot = _assemble(
            bindings=[_binding(10)],
            endpoints=[_endpoint(10, deployment_id="dep-1", name="qwen-部署", engine_type="vllm", served_model="qwen")],
            deployments=deployments,
            replicas_by_deployment=replicas,
            engines_by_deployment=engines,
            assignments_by_deployment=assignments,
            gpus_by_uuid=gpus,
            nodes_by_id=nodes,
            cluster_names={3: "生产集群"},
            models_by_id=models,
        )
        assert snapshot.source == "local"
        card = snapshot.deployments[0]
        assert card.ready_replicas == 2
        assert card.total_replicas == 3
        assert card.tp == 2 and card.pp == 1
        assert card.gpu_models == [svc.GpuModelCount(name="NVIDIA GeForce RTX 4090", count=4)]
        assert card.vram_per_gpu_gb == [24.0]
        assert card.allocated_vram_gb == 84.0
        assert card.node_hostnames == ["gpu-host-1", "gpu-host-2"]
        assert card.cluster_name == "生产集群"
        assert card.max_model_len == 8192
        assert card.image == "llmpod/vllm" and card.image_tag == "0.34.0"
        assert card.quantization == "fp8" and card.size_gb == 38.5 and card.native_context == 131072
        assert card.endpoint_ids == [10]

    def test_local_runtime_context_is_used_when_registration_is_empty(self):
        """本地端点的登记上下文没人写：可信上限取部署的运行时上下文。"""
        snapshot = _assemble(
            route=_route(context_length=None),
            bindings=[_binding(10)],
            endpoints=[_endpoint(10, deployment_id="dep-1", context_window=None)],
            deployments={"dep-1": _deployment("dep-1")},
        )
        assert snapshot.executable_context == 8192
        assert snapshot.context_source == "部署运行时配置"
        assert snapshot.bindings[0].runtime_context == 8192

    def test_no_assignments_means_no_vram_figure(self):
        snapshot = _assemble(
            bindings=[_binding(10)],
            endpoints=[_endpoint(10, deployment_id="dep-1")],
            deployments={"dep-1": _deployment("dep-1")},
        )
        card = snapshot.deployments[0]
        assert card.allocated_vram_gb is None
        assert card.gpu_models == []
        assert card.node_hostnames == []
        assert card.total_replicas == 0 and card.ready_replicas == 0

    def test_zero_allocation_is_reported_as_zero(self):
        """有分配记录、合计为 0：如实报 0，不是「未提供」。"""
        snapshot = _assemble(
            bindings=[_binding(10)],
            endpoints=[_endpoint(10, deployment_id="dep-1")],
            deployments={"dep-1": _deployment("dep-1")},
            assignments_by_deployment={"dep-1": [_assignment("dep-1", "gpu-0", allocated=0.0)]},
        )
        assert snapshot.deployments[0].allocated_vram_gb == 0.0


class TestMixedSource:
    def test_local_and_external_is_mixed(self):
        endpoints = [
            _endpoint(1, deployment_id="dep-1", name="本地"),
            _endpoint(2, name="外部", provider_name="OpenAI"),
        ]
        snapshot = _assemble(
            bindings=[_binding(1), _binding(2)],
            endpoints=endpoints,
            deployments={"dep-1": _deployment("dep-1")},
        )
        assert snapshot.source == "mixed"
        assert len(snapshot.bindings) == 2
        assert len(snapshot.deployments) == 1


class TestNoSecrets:
    def test_api_key_never_appears(self):
        """快照里不得出现端点的上游 Key。"""
        endpoint = _endpoint(1)
        endpoint.api_key = "sk-upstream-secret"
        snapshot = _assemble(bindings=[_binding(1)], endpoints=[endpoint])
        dumped = snapshot.model_dump_json()
        assert "sk-upstream-secret" not in dumped
        assert "api_key" not in dumped

    def test_binding_whose_endpoint_row_is_missing_is_skipped(self):
        """端点行缺失（被删）的绑定直接跳过，不编造。"""
        snapshot = _assemble(bindings=[_binding(1), _binding(99)], endpoints=[_endpoint(1)])
        assert [b.endpoint_id for b in snapshot.bindings] == [1]
        assert snapshot.source == "external"
