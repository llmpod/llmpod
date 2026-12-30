"""分片上传的会话声明。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class DeclareFileSpec(BaseModel):
    """单个文件在会话中的声明：目标名 + 总大小 + 分片数 + 单分片大小。

    分片 sha **不在 declare 声明**——上传时每个分片自带 sha（``/part`` 的
    ``sha256`` 表单字段），服务端重算比对。故大文件无需先全量算 hash 即可开传。
    """

    name: str = Field(..., description="目标文件名（合并后的最终名，含扩展名）")
    size: int = Field(..., ge=0, description="文件总大小（字节）")
    total_parts: int = Field(..., ge=1, description="分片总数")
    part_size: int = Field(..., ge=1, description="单分片大小（字节，末片可小于）")


class DeclareRequest(BaseModel):
    """建会话请求：name + 多文件声明（分片数/大小，不含 sha——sha 上传时随分片带）。"""

    name: str = Field(..., description="staged 目录名（清洗后用作磁盘子目录，防穿越）")
    files: list[DeclareFileSpec] = Field(..., min_length=1, description="本会话要上传的文件清单")
