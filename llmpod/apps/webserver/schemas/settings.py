"""平台设置。"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from llmpod.services.settings_service import SettingsPayload


class SettingsUpdateRequest(SettingsPayload):
    """部分更新请求体：合法键集合单点继承自 ``SettingsPayload``。

    ``model_dump(exclude_unset=True)`` 区分「没传」与「传 null」——缺省键保持库中值、
    显式 null/空串清空、有值覆写。字段级格式校验（hex / mode / URL scheme）由 service
    写路径执行——非法有值 raise 422。
    """


class SettingsAdminData(SettingsPayload):
    """管理端回显：全局设置字段 + 更新元数据。"""

    updated_by: int | None = Field(None, description="最后更新人用户ID（可空）")
    updated_at: datetime | None = Field(None, description="最后更新时间（可空）")
