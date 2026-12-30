"""基准测试服务层：取数 → 装配链路（FakeSession，ORM 对象不落库）。"""

from __future__ import annotations

from datetime import datetime, timezone

from llmpod.apps.manager.deployment.models import (
    DeploymentGpuAssignment,
    ModelDeployment,
    ModelDeploymentInstance,
    ModelDeploymentReplica,
)
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.models import (
    Cluster,
    Model,
    ModelEndpoint,
    Node,
    Route,
    RouteBinding,
)
from llmpod.apps.manager.benchmark import benchmark_service as svc
from tests.integration._fakes import FakeSession


def _route(route_id: int, name: str = "m", **overrides) -> Route:
    fields = dict(
        id=route_id,
        name=name,
        status="published",
        model_type="llm",
        context_length=32000,
        failover_enabled=True,
        failover_max_retries=2,
        tags=[],
    )
    return Route(**{**fields, **overrides})


def _seed_local_deployment(db: FakeSession, *, deployment_id: str, cluster_id: int) -> None:
    """一个本地部署：2 个副本（1 个 serving）、2 张卡分布在 2 个节点、1 个模型、1 个集群。

    FakeSession 按主键索引存储，ORM 对象必须带互不相同的 ``id``——两张卡若都不给 id，
    会在替身里撞成同一行、后一张覆盖前一张。
    """
    now = datetime.now(timezone.utc)
    db.preload(Cluster(id=cluster_id, name=f"集群{cluster_id}", type="docker", status="active"))
    db.preload(
        ModelDeployment(
            deployment_id=deployment_id,
            cluster_id=cluster_id,
            name=f"部署-{deployment_id}",
            model_id=7,
            engine="vllm",
            status="running",
            spec={"topology": {"max_model_len": 8192}},
        )
    )
    db.preload(Model(id=7, name="m7", model_type="llm", quantization="fp8", size_gb=10.0))
    for seq, status in ((0, "serving"), (1, "down")):
        replica_id = f"{deployment_id}-r{seq}"
        db.preload(ModelDeploymentReplica(replica_id=replica_id, deployment_id=deployment_id, seq=seq, status=status))
        db.preload(
            ModelDeploymentInstance(
                instance_id=f"{replica_id}-engine",
                replica_id=replica_id,
                role="full",
                tp=1,
                pp=1,
                ep=1,
                nnodes=1,
                status="ready",
            )
        )
    for index, node_id in enumerate(("node-a", "node-b")):
        gpu_uuid = f"gpu-{deployment_id}-{index}"
        db.preload(
            Gpu(
                id=100 + index,
                uuid=gpu_uuid,
                node_id=node_id,
                index=index,
                name="RTX 4090",
                arch="nvidia",
                total_vram_gb=24.0,
                status="online",
            )
        )
        db.preload(
            DeploymentGpuAssignment(
                id=200 + index,
                deployment_id=deployment_id,
                gpu_uuid=gpu_uuid,
                gpu_memory_utilization=0.9,
                allocated_vram_gb=21.0,
                resource_type="gpu",
                allocated_at=now,
            )
        )
    db.preload(Node(id="node-a", hostname="host-a", cluster_id=cluster_id, ip="10.0.0.1", status="online"))
    db.preload(Node(id="node-b", hostname="host-b", cluster_id=cluster_id, ip="10.0.0.2", status="online"))


class TestSnapshotsForRoutes:
    async def test_empty_input_makes_no_queries(self):
        assert await svc.snapshots_for_routes(FakeSession(), []) == {}

    async def test_external_only_route(self):
        db = FakeSession()
        route = _route(1, name="external-model")
        db.preload(route)
        db.preload(RouteBinding(id=1, route_id=1, endpoint_id=11, weight=1, priority=0, enabled=True))
        db.preload(
            ModelEndpoint(
                id=11,
                name="OpenAI 主端点",
                engine_type="external",
                protocol="openai",
                api_base="https://api.openai.com/v1",
                served_model="gpt-4o",
                provider_name="OpenAI",
                context_window=128_000,
                health_status="healthy",
                enabled=True,
            )
        )
        snapshots = await svc.snapshots_for_routes(db, [route])
        assert set(snapshots) == {1}
        snapshot = snapshots[1]
        assert snapshot.source == "external"
        assert snapshot.name == "external-model"
        assert [b.endpoint_id for b in snapshot.bindings] == [11]
        assert snapshot.executable_context == 32_000
        assert snapshot.deployments == []

    async def test_local_deployment_card_from_database_rows(self):
        db = FakeSession()
        route = _route(2, name="local-model")
        db.preload(route)
        db.preload(RouteBinding(id=2, route_id=2, endpoint_id=21, weight=1, priority=0, enabled=True))
        db.preload(
            ModelEndpoint(
                id=21,
                deployment_id="dep-1",
                model_deployment_replica_id="dep-1-r0",
                name="部署-dep-1",
                engine_type="vllm",
                protocol="openai",
                api_base="http://10.0.0.1:8000",
                served_model="m7",
                context_window=None,
                health_status="healthy",
                enabled=True,
            )
        )
        _seed_local_deployment(db, deployment_id="dep-1", cluster_id=3)
        snapshots = await svc.snapshots_for_routes(db, [route])
        snapshot = snapshots[2]
        assert snapshot.source == "local"
        card = snapshot.deployments[0]
        assert card.deployment_id == "dep-1"
        assert card.ready_replicas == 1 and card.total_replicas == 2
        assert card.gpu_models[0].count == 2
        assert card.node_hostnames == ["host-a", "host-b"]
        assert card.cluster_name == "集群3"
        assert card.allocated_vram_gb == 42.0
        assert card.max_model_len == 8192
        assert card.quantization == "fp8"
        # 本地端点的登记上下文为空 → 取部署运行时上下文
        assert snapshot.bindings[0].runtime_context == 8192
        assert snapshot.executable_context == 8192  # min(32000, 8192)

    async def test_two_routes_do_not_share_resources(self):
        """两条路由各自装配，资源不串。"""
        db = FakeSession()
        route_a = _route(1, name="a")
        route_b = _route(2, name="b")
        db.preload(route_a)
        db.preload(route_b)
        db.preload(RouteBinding(id=1, route_id=1, endpoint_id=11, weight=1, priority=0, enabled=True))
        db.preload(RouteBinding(id=2, route_id=2, endpoint_id=22, weight=1, priority=0, enabled=True))
        for endpoint_id, provider in ((11, "OpenAI"), (22, "SiliconFlow")):
            db.preload(
                ModelEndpoint(
                    id=endpoint_id,
                    name=f"ep-{endpoint_id}",
                    engine_type="external",
                    protocol="openai",
                    api_base="https://x/v1",
                    served_model="m",
                    provider_name=provider,
                    context_window=4096,
                    health_status="healthy",
                    enabled=True,
                )
            )
        snapshots = await svc.snapshots_for_routes(db, [route_a, route_b])
        assert snapshots[1].bindings[0].provider_name == "OpenAI"
        assert snapshots[2].bindings[0].provider_name == "SiliconFlow"

    async def test_local_deployment_cards_stay_with_their_own_route(self):
        """目录接口一次装配全部模型：每个模型只能带上自己端点挂着的本地部署卡。

        ``deployments`` 等字典是整批共用的，装配时若照着它遍历，model-A 的快照会带上
        model-B 的部署卡（GPU 型号、显存合计、主机名），纯外部的模型也会带上所有本地
        部署的卡——这些随后被冻结进每个 run 的模型快照。
        """
        db = FakeSession()
        route_a = _route(1, name="model-A")
        route_b = _route(2, name="model-B")
        route_c = _route(3, name="model-external-only")
        for route in (route_a, route_b, route_c):
            db.preload(route)
        # 端点 11 → 部署 dep-A，端点 22 → 部署 dep-B，端点 33 → 外部
        for binding_id, route_id, endpoint_id in ((1, 1, 11), (2, 2, 22), (3, 3, 33)):
            db.preload(
                RouteBinding(
                    id=binding_id, route_id=route_id, endpoint_id=endpoint_id, weight=1, priority=0, enabled=True
                )
            )
        # upstream_type 不是列：按 deployment_id 有没有值推导，不用也不能传
        for endpoint_id, name, deployment_id, engine_type in (
            (11, "ep-A", "dep-A", "vllm"),
            (22, "ep-B", "dep-B", "vllm"),
            (33, "ep-ext", None, "external"),
        ):
            db.preload(
                ModelEndpoint(
                    id=endpoint_id,
                    name=name,
                    engine_type=engine_type,
                    protocol="openai",
                    api_base="https://x/v1",
                    served_model="m",
                    deployment_id=deployment_id,
                    context_window=None,
                    health_status="healthy",
                    enabled=True,
                )
            )
        now = datetime.now(timezone.utc)
        for suffix in ("A", "B"):
            db.preload(
                ModelDeployment(
                    deployment_id=f"dep-{suffix}",
                    cluster_id=None,
                    name=f"部署-{suffix}",
                    model_id=None,
                    engine="vllm",
                    status="running",
                    spec={"topology": {"max_model_len": 8192}},
                )
            )
            gpu_uuid = f"gpu-{suffix}"
            db.preload(
                Gpu(
                    id=100 if suffix == "A" else 101,
                    uuid=gpu_uuid,
                    node_id="node-a",
                    index=0,
                    name="RTX 4090",
                    arch="nvidia",
                    total_vram_gb=24.0,
                    status="online",
                )
            )
            db.preload(
                DeploymentGpuAssignment(
                    id=200 if suffix == "A" else 201,
                    deployment_id=f"dep-{suffix}",
                    gpu_uuid=gpu_uuid,
                    gpu_memory_utilization=0.9,
                    allocated_vram_gb=21.0,
                    resource_type="gpu",
                    allocated_at=now,
                )
            )

        snapshots = await svc.snapshots_for_routes(db, [route_a, route_b, route_c])

        def cards_of(route: Route) -> list[str]:
            return [card.deployment_id for card in snapshots[route.id].deployments]

        assert cards_of(route_a) == ["dep-A"], "model-A 带上了别人的部署卡"
        assert cards_of(route_b) == ["dep-B"], "model-B 带上了别人的部署卡"
        assert cards_of(route_c) == [], "纯外部模型不该有任何本地部署卡"
        assert snapshots[1].deployments[0].endpoint_ids == [11]
        assert snapshots[2].deployments[0].endpoint_ids == [22]

    async def test_binding_to_deleted_endpoint_is_ignored(self):
        db = FakeSession()
        route = _route(1)
        db.preload(route)
        db.preload(RouteBinding(id=1, route_id=1, endpoint_id=404, weight=1, priority=0, enabled=True))
        snapshots = await svc.snapshots_for_routes(db, [route])
        assert snapshots[1].bindings == []
        assert snapshots[1].executable_context == 32_000  # 只剩发布配置
        assert snapshots[1].context_source == "发布配置"


class TestListBenchmarkModels:
    async def test_multimodal_included_embedding_and_unpublished_excluded(self):
        """目录收文本 + 多模态（都有 openai chat 端点），embedding 压不到、未发布的都不进目录。"""
        db = FakeSession()
        db.preload(_route(1, name="b-text", model_type="llm"))
        db.preload(_route(2, name="a-vision", model_type="multimodal"))
        db.preload(_route(3, name="c-embed", model_type="embedding"))
        db.preload(_route(4, name="d-off", model_type="llm", status="unpublished"))
        snapshots = await svc.list_benchmark_models(db)
        assert [snapshot.name for snapshot in snapshots] == ["a-vision", "b-text"]
