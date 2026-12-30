"""集群管理。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.cluster import Cluster

ClusterOut: type[BaseModel] = orm_schema(Cluster)


class ClusterDetailOut(ClusterOut):
    """集群 + 节点 / GPU 统计（聚合）。

    ``node_count`` / ``online_node_count`` / ``gpu_count`` 由 ``enrich_clusters``（cluster_service）装配。
    """

    node_count: int = Field(default=0, description="集群下节点总数（聚合装配）")
    online_node_count: int = Field(default=0, description="集群下在线节点数（status=online）")
    gpu_count: int = Field(default=0, description="集群下 GPU 总数（经 node 聚合）")


# 可创建的集群类型：K8s 编排未实现，暂注释掉不开放（DB CHECK 仍保留 'k8s' 枚举占位）；接入后取消注释即恢复
CREATABLE_CLUSTER_TYPES = (
    "docker",
    # "k8s",
)


class CreateClusterRequest(BaseModel):
    name: str = Field(..., description="集群名称")
    type: str = Field(..., description=f"集群类型：{' | '.join(CREATABLE_CLUSTER_TYPES)}")
    description: str = Field("", description="集群描述，可空")


class UpdateClusterRequest(BaseModel):
    name: str | None = Field(None, description="集群名称；不传则不修改")
    description: str | None = Field(None, description="集群描述；不传则不修改")
    status: str | None = Field(None, description="集群状态：active | inactive；不传则不修改")


class ClusterDeleteData(BaseModel):
    """删除集群回执（集群下仍有节点时拒绝）。"""

    id: int = Field(..., description="被删集群ID")
    deleted: bool = Field(True, description="删除是否生效")
