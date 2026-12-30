"""生成通用标识符。"""

import uuid


def generate_uuid() -> str:
    """生成 UUID4 字符串。"""
    return str(uuid.uuid4())
