"""权限声明对应的数据库模型，按需从此包导入。"""

from .permission import Permission
from .role import Role
from .role_permission import RolePermission
from .user_role import UserRole

__all__ = ["Permission", "Role", "RolePermission", "UserRole"]
