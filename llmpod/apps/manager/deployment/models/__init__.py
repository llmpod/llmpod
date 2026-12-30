"""Manager 部署日志与资源分配模型。"""

from .deploy_log import DeployLog
from .deployment_gpu_assignment import DeploymentGpuAssignment

__all__ = ["DeployLog", "DeploymentGpuAssignment"]
