"""Manager 部署、实例、模型副本和资源分配模型。"""

from .deploy_log import DeployLog
from .deployment_gpu_assignment import DeploymentGpuAssignment
from .node_model import NodeModel
from .model_deployment import ModelDeployment
from .model_deployment_replica import ModelDeploymentReplica
from .model_deployment_instance import ModelDeploymentInstance
from .instance import Instance

__all__ = [
    "DeployLog",
    "DeploymentGpuAssignment",
    "NodeModel",
    "ModelDeployment",
    "ModelDeploymentReplica",
    "ModelDeploymentInstance",
    "Instance",
]
