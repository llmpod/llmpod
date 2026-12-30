"""从 ORM 列及其注释生成响应模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, create_model
from sqlalchemy import inspect as sa_inspect


def orm_schema(
    orm_cls: type,
    name: str | None = None,
    exclude: list[str] | None = None,
    descriptions: dict[str, str] | None = None,
    jsonb_types: dict[str, type] | None = None,
) -> type[BaseModel]:
    """从 SQLAlchemy ORM 模型动态生成 Pydantic 模型，免去为每张表手写 DTO。

    - 设置 ``from_attributes=True``，可直接传 ORM 对象（无需手挑字段）。
    - ``exclude``：排除敏感字段（如 password_hash）。
    - 字段描述默认取自 ORM 列的 ``comment=``；如个别字段需覆盖（或列上不便写注释），
      可经 ``descriptions={字段名: 描述}`` 传入，优先级高于列注释。

    例::

        GpuOut = orm_schema(Gpu)
        UserOut = orm_schema(User, exclude=["password_hash"])
        RoleOut = orm_schema(Role, exclude=["created_at", "updated_at"])
    """
    mapper = sa_inspect(orm_cls)
    exclude_set = set(exclude or [])
    desc_map = descriptions or {}
    jsonb_map = jsonb_types or {}
    fields: dict[str, Any] = {}
    for col in mapper.columns:
        if col.key in exclude_set:
            continue
        # 处理 JSONB 类型：优先用 jsonb_types 显式指定，否则 Any
        from sqlalchemy.dialects.postgresql import JSONB

        if isinstance(col.type, JSONB):
            py_type = jsonb_map.get(col.key, Any)
        else:
            try:
                py_type = col.type.python_type
            except (NotImplementedError, AttributeError):
                py_type = Any
        if col.nullable:
            py_type = py_type | None
        default = None if col.nullable else ...

        # 字段描述：显式 descriptions 优先，其次 ORM 列 comment（单一数据源）
        desc = desc_map.get(col.key) or getattr(col, "comment", None)
        if desc:
            # 有描述时构造 FieldInfo，保留必填/可空语义
            if default is ...:
                fields[col.key] = (py_type, Field(..., description=desc))
            else:
                fields[col.key] = (py_type, Field(default=default, description=desc))
        else:
            fields[col.key] = (py_type, default)
    return create_model(
        name or f"{orm_cls.__name__}Schema",
        __config__=ConfigDict(from_attributes=True),
        **fields,
    )
