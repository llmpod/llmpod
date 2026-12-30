"""菜单注册表：菜单声明（路由路径 + 名称 + 可见性规则）的唯一定义处。

菜单不是权限——控制入口展示，不参与 RBAC。API 安全始终由路由上的
``require_permission`` 把门，菜单只决定「侧边栏给不给用户看」。

- ``required``：该菜单背后的功能权限（OR 语义，持有任一即可见）。
  想不给某人看某菜单 = 不授予对应的 Read 权限即可。空 = 对该域全员
  可见（无后端权限门的页面，如个人设置；在线调试走推理代理的 Key 鉴权而非
  管理端权限）；
- 注册表本身：按 scope 查询该侧全部菜单声明，供可见性过滤与用户自助
  开关的白名单校验。开关身份是裸 path（不带 scope），两侧路径前缀
  （/admin、/tenant）不得重复。
"""

from __future__ import annotations

from dataclasses import dataclass

from llmpod.permission import SCOPE_PLATFORM, SCOPE_TENANT, permissions
from llmpod.permission.registry import PermSpec, registered_permissions

# 进程级菜单注册表：key = (scope, path)
_MENUS: dict[tuple[str, str], MenuSpec] = {}


@dataclass(frozen=True)
class MenuSpec:
    """一个菜单的声明：路由路径 + 名称 + 可见性规则。"""

    path: str
    title: str
    scope: str
    required: tuple[PermSpec, ...] = ()

    @property
    def required_codes(self) -> tuple[str, ...]:
        """背后功能权限码列表（管理端展示用）。"""
        return tuple(p.code for p in self.required)


def _menu(
    scope: str,
    path: str,
    title: str,
    required: tuple[PermSpec, ...] = (),
) -> MenuSpec:
    """声明一个菜单并登记进菜单注册表（同 (scope, path) 重复声明后者覆盖）。"""
    spec = MenuSpec(path=path, title=title, scope=scope, required=required)
    _MENUS[(scope, path)] = spec
    return spec


def menus_by_scope(scope: str) -> list[MenuSpec]:
    """返回指定域的全部菜单声明，按 path 排序（确定性顺序）。"""
    return sorted((m for m in _MENUS.values() if m.scope == scope), key=lambda m: m.path)


def declared_menu_paths(scope: str | None = None) -> set[str]:
    """已声明菜单的 path 集合（开关存量值 sanitize / 写侧白名单用）。

    ``scope`` 给定时只返回该域（用户自助开关只认本人所属域路径，防越域配置）。
    """
    return {m.path for m in _MENUS.values() if scope is None or m.scope == scope}


# ===== 管理端菜单（scope=platform）=====
# 声明只进菜单注册表（非权限）；required = 可见性判定（OR：持任一即可见；
# 空 = 平台域全员可见）。登录页 /admin/login 无需登录、非菜单，不声明。
_menu(SCOPE_PLATFORM, "/admin/dashboard", "总览大屏", (permissions.DASHBOARD_READ,))
_menu(SCOPE_PLATFORM, "/admin/statistics", "调用统计", (permissions.REQUEST_LOG_READ,))
_menu(SCOPE_PLATFORM, "/admin/engine-dashboard", "推理引擎", (permissions.DASHBOARD_READ,))
_menu(SCOPE_PLATFORM, "/admin/node-list", "节点列表", (permissions.NODE_READ,))
_menu(SCOPE_PLATFORM, "/admin/node-pool", "节点池", (permissions.CLUSTER_READ,))
_menu(SCOPE_PLATFORM, "/admin/deploy", "部署管理", (permissions.MODEL_DEPLOYMENT_READ,))
_menu(SCOPE_PLATFORM, "/admin/model-management", "模型管理", (permissions.MODEL_READ,))
_menu(SCOPE_PLATFORM, "/admin/model-release", "模型发布", (permissions.PUBLISH_READ,))
_menu(SCOPE_PLATFORM, "/admin/tenant-management", "租户管理", (permissions.PLATFORM_TENANT_READ,))
_menu(SCOPE_PLATFORM, "/admin/user", "用户管理", (permissions.ADMIN_USER_READ,))
_menu(SCOPE_PLATFORM, "/admin/role", "角色管理", (permissions.ACCESS_READ,))
_menu(SCOPE_PLATFORM, "/admin/playground", "在线调试", (permissions.INFERENCE_DEBUG,))
_menu(SCOPE_PLATFORM, "/admin/benchmark", "基准测试", (permissions.BENCHMARK_READ,))
_menu(SCOPE_PLATFORM, "/admin/model-mark", "模型市场", (permissions.PUBLISH_READ,))
_menu(SCOPE_PLATFORM, "/admin/api-key", "API 密钥", (permissions.API_KEY_READ,))
_menu(SCOPE_PLATFORM, "/admin/logs", "审计日志", (permissions.AUDIT_LOG_READ,))
_menu(SCOPE_PLATFORM, "/admin/bills", "计量计费", (permissions.REQUEST_LOG_READ,))
_menu(SCOPE_PLATFORM, "/admin/config", "通用设置", (permissions.SETTINGS_READ,))
_menu(SCOPE_PLATFORM, "/admin/about", "关于")


# ===== 租户端菜单（scope=tenant）=====
# 声明只进菜单注册表（非权限）；required = 可见性判定（OR：持任一即可见；
# 空 = 租户域全员可见）。登录页 /tenant/login 无需登录、非菜单，不声明。
_menu(SCOPE_TENANT, "/tenant/console", "控制台", (permissions.TENANT_TENANT_READ,))
_menu(SCOPE_TENANT, "/tenant/model-mark", "模型市场", (permissions.TENANT_MODEL_READ,))
_menu(SCOPE_TENANT, "/tenant/playground", "在线调试")
_menu(SCOPE_TENANT, "/tenant/api-key", "API 密钥", (permissions.TENANT_API_KEY_READ,))
_menu(SCOPE_TENANT, "/tenant/statistics", "调用统计", (permissions.TENANT_DASHBOARD_READ,))
_menu(SCOPE_TENANT, "/tenant/cost", "费用中心", (permissions.TENANT_WALLET_READ,))
_menu(SCOPE_TENANT, "/tenant/team", "团队管理", (permissions.TENANT_USER_READ,))
_menu(SCOPE_TENANT, "/tenant/logs", "审计日志", (permissions.TENANT_AUDIT_LOG_READ,))
_menu(SCOPE_TENANT, "/tenant/auth", "角色权限", (permissions.TENANT_ACCESS_READ,))
_menu(SCOPE_TENANT, "/tenant/config", "个人设置")
_menu(SCOPE_TENANT, "/tenant/about", "关于")


def check_menu_consistency() -> list[str]:
    """检查菜单引用的权限码是否已登记。"""
    registered_codes = {p.code for p in registered_permissions()}
    warnings: list[str] = []
    for spec in menus_by_scope(SCOPE_PLATFORM) + menus_by_scope(SCOPE_TENANT):
        for perm in spec.required:
            if perm.code not in registered_codes:
                warnings.append(f"菜单 {spec.path} 引用了未注册的权限 {perm.code}")
    return warnings
