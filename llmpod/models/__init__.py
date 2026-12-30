"""共享 ORM 模型。完整建表元数据由 llmpod.db.model_registry.register_models 提供。"""

from llmpod.db.base import Base
from llmpod.models.cluster import Cluster
from llmpod.models.node import Node
from llmpod.models.tenant import Tenant
from llmpod.models.system_config import SystemConfig
from llmpod.models.audit_log import AuditLog

# 模型资产和服务端点
from llmpod.models.model import Model
from llmpod.models.model_endpoint import ModelEndpoint

# API 网关配置态（ProxyServer）
from llmpod.models.api_key import ApiKey
from llmpod.models.route import Route
from llmpod.models.route_binding import RouteBinding
from llmpod.models.tenant_model_block import TenantModelBlock

# API 网关运行态（调用计量）
from llmpod.models.request_log import RequestLog

# 钱包余额 + 流水账（计费）
from llmpod.models.wallet import Wallet
from llmpod.models.balance_transaction import BalanceTransaction

__all__ = [
    "Base",
    "Cluster",
    "Node",
    "Tenant",
    "SystemConfig",
    "AuditLog",
    # 模型资产和服务端点
    "Model",
    "ModelEndpoint",
    # API 网关配置态
    "ApiKey",
    "Route",
    "RouteBinding",
    "TenantModelBlock",
    # API 网关运行态
    "RequestLog",
    # 钱包余额 + 流水账（计费）
    "Wallet",
    "BalanceTransaction",
]
