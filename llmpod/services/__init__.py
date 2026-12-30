"""历史包级接口按需加载，避免导入任一公共服务时启动组件的导入链。"""

from importlib import import_module

_EXPORTS = {
    "authenticate": "llmpod.apps.webserver.services.auth.auth_service",
    "logout": "llmpod.apps.webserver.services.auth.auth_service",
    "register_node": "llmpod.apps.manager.nodes.registration",
    "sync_gpus": "llmpod.apps.manager.nodes.registration",
    "mark_node_offline": "llmpod.apps.manager.nodes.registration",
    "validate_cluster": "llmpod.services.cluster_access",
    "create_cluster": "llmpod.apps.webserver.services.cluster_service",
    "delete_cluster": "llmpod.apps.webserver.services.cluster_service",
    "list_clusters": "llmpod.apps.webserver.services.cluster_service",
    "get_cluster": "llmpod.apps.webserver.services.cluster_service",
    "update_cluster": "llmpod.apps.webserver.services.cluster_service",
    "get_role_permissions": "llmpod.services.permission_service",
    "get_user_permissions": "llmpod.services.permission_service",
    "user_has_permission": "llmpod.services.permission_service",
    "assert_not_last_admin": "llmpod.apps.webserver.services.access.user_service",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module), name)
