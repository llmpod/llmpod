"""VoiceMapping ORM 模型（TTS 音色归属映射，数据面读写）。

omni 引擎的音色是部署内全局共享（同名覆盖、跨部署不可见），归属隔离是网关
职责。本表承载平台侧归属：

- 平台音色 id（``voice_`` 前缀 + 随机串，调用方可见、跨改名稳定引用）；
- 展示名（调用方起的名字，注册时 strip+小写归一，同一 Key 内唯一——「填自己
  起的名字」直接能用，遮蔽同名预置音色）；
- 引擎侧唯一名（``t{租户}k{key}{随机}`` 形状，转发时换名用，**永不示出**，
  同形状的入参一律拒收防真名泄漏被冒用）；
- 归属（api_key_id，逻辑外键；租户归属走 Key 的 tenant_id，本表不冗余存——
  网关侧所有查询都按 Key 过滤，审计行直接读请求上下文的租户）；
- 注册时的部署绑定（deployment_id，逻辑外键）——音色物理存在引擎卷里，
  注册到哪个部署就只能路由到哪个部署使用。

无物理 ForeignKey（全仓约定）；表由管理端 init_db.py 建，网关只读写。
"""

from __future__ import annotations


from sqlalchemy import Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from llmpod.db.base import Base, IntIdMixin, TimestampMixin

# 引擎侧唯一名的形状与长度（生成规则见 apps/proxyserver/voice.py；列宽与其对齐）
ENGINE_VOICE_NAME_MAX_CHARS = 64
# 展示名列宽（注册端点的长度校验与此同源，超宽 flush 会 DataError）
VOICE_NAME_MAX_CHARS = 255


class VoiceMapping(Base, IntIdMixin, TimestampMixin):
    """TTS 音色归属映射（平台 id ↔ 展示名 ↔ 引擎唯一名，归属 = API Key）。"""

    __tablename__ = "voice_mapping"

    # 平台音色 id：voice_ + 12 位随机（hex）。对外 API 的稳定引用（注册响应
    # 返回 {id, name} 双字段：id 给程序、name 给人看）
    platform_id: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="平台音色 id（voice_ 前缀+随机串，对外稳定引用）"
    )
    display_name: Mapped[str] = mapped_column(
        String(VOICE_NAME_MAX_CHARS),
        nullable=False,
        comment="展示名（调用方起的名字，注册时小写归一，同一 Key 内唯一）",
    )
    # 归属 Key（逻辑外键 → api_key.id）：list/解析/删除都按它过滤。租户归属
    # 不在本表冗余（查询全按 Key，租户维度从 Key 的 tenant_id 取）
    api_key_id: Mapped[int] = mapped_column(Integer, nullable=False, comment="归属 API Key（逻辑外键 → api_key.id）")
    # 引擎侧唯一名：t{tenant}k{key}{随机}。网关生成、永不示出；同形状入参拒收
    engine_name: Mapped[str] = mapped_column(
        String(ENGINE_VOICE_NAME_MAX_CHARS),
        nullable=False,
        comment="引擎侧唯一名（t{租户}k{key}{随机}，网关生成永不示出；转发换名用）",
    )
    # 注册路由到的部署（逻辑外键 → model_deployment.id）：音色存在该部署引擎卷
    # 里，跨部署不可见（failover 到别的部署时报 Invalid voice 是引擎侧事实）
    deployment_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="注册路由到的部署（逻辑外键 → model_deployment.id；音色存在该部署引擎卷）",
    )
    # 注册实际落到的端点行（逻辑外键 → model_endpoint.id）：删除时按它解析转发
    # 地址；端点已删则按 deployment_id 兜底找同部署端点
    endpoint_id: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="注册落到的端点行（逻辑外键 → model_endpoint.id；删除转发按它解析，删了按部署兜底）",
    )

    __table_args__ = (
        # api_key_id-only 查询由 uq_voice_mapping_key_name 的最左列覆盖，不另建
        # 单列索引（纯写放大：注册/删除路径每次都多维护一份）
        Index("uq_voice_mapping_platform_id", "platform_id", unique=True),
        Index("uq_voice_mapping_key_name", "api_key_id", "display_name", unique=True),
    )

    def __repr__(self) -> str:
        return f"<VoiceMapping id={self.id} platform_id={self.platform_id!r} key={self.api_key_id}>"
