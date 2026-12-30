"""WebServer 通用响应封装。业务模型从对应的 schema 模块导入。"""

from llmpod.apps.webserver.schemas.response import PaginatedResponse, Result, success

__all__ = ["PaginatedResponse", "Result", "success"]
