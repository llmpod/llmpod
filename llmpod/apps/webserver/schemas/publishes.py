"""模型发布与路由绑定。"""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.apps.webserver.schemas.request import INT32_MAX, NUMERIC_12_6_MAX
from llmpod.config.enums import ModelType
from llmpod.models.route import Route
from llmpod.models.route_binding import RouteBinding

RouteOut: type[BaseModel] = orm_schema(Route)
RouteBindingOut: type[BaseModel] = orm_schema(RouteBinding)


class PublishOut(BaseModel):
    """对外服务视图：路由 + 成员列表（关联装配）。"""

    route: RouteOut
    bindings: list[RouteBindingOut]


def _validate_image_tiers(tiers: list[dict] | None) -> list[dict] | None:
    """文生图档表入界校验（创建/更新两请求模型共用；不合法抛 ValueError → 422）。

    量级对齐落账/计费列：price 与 request_log.cost 同宽（NUMERIC_12_6_MAX），
    until_edge 与 request_log.image_size_tier 同宽（INT32_MAX）。畸形档若放行
    入库，计费侧会防御性跳过（整条路由静默免费、管理员无感知）；超界价则
    结算费用溢出 cost 列、把整行计量打丢——两条都必须在入口拦下。JSONB 里
    存的是校验后的原值（不做归一化改写）。
    """
    if tiers is None:
        return tiers
    for i, tier in enumerate(tiers, start=1):
        unknown_keys = set(tier) - {"until_edge", "price"}
        if unknown_keys:
            # 键名笔误（如 unitl_edge）会让该档被当成无上界末档、语义静默漂移
            raise ValueError(f"第 {i} 档含未知字段 {sorted(unknown_keys)}（只认 until_edge / price）")
        try:
            price = Decimal(str(tier.get("price")))
        except Exception:
            raise ValueError(f"第 {i} 档 price 不可解析（元/张）") from None
        if not price.is_finite() or not 0 <= price <= NUMERIC_12_6_MAX:
            raise ValueError(f"第 {i} 档 price 超出 [0, {NUMERIC_12_6_MAX}]")
        until = tier.get("until_edge")
        if until is None:
            continue
        if isinstance(until, bool) or not isinstance(until, int) or not 0 < until <= INT32_MAX:
            raise ValueError(f"第 {i} 档 until_edge 须为正整数（≤ {INT32_MAX}），省略表示无上界末档")
    return tiers


class CreateBindingSpec(BaseModel):
    """创建路由时随请求挂上的初始成员。"""

    endpoint_id: int = Field(..., description="端点ID（→ model_endpoint.id）")
    weight: int | None = Field(None, ge=1, le=INT32_MAX, description="协议内权重，缺省 1")
    priority: int | None = Field(None, le=INT32_MAX, description="优先级，缺省 0")


class CreateRouteRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255, description="对外模型名（client 请求的 model 字段，全局唯一）")
    model_type: str = Field(
        ModelType.LLM.value,
        max_length=50,
        description="模型类别：llm | multimodal | embedding | rerank | image | stt | tts",
    )
    description: str | None = Field(None, description="模型描述（模型中心展示，可空）")
    context_length: int | None = Field(
        None, gt=0, le=INT32_MAX, description="最大上下文长度（tokens；部署自动发布会带入，管理端可改，可空）"
    )
    tags: list[str] = Field(default_factory=list, description="能力标签（展示用，系统不处理；如 思考/工具调用/视觉）")
    input_price_per_mtok: Decimal | None = Field(
        None,
        ge=0,
        le=NUMERIC_12_6_MAX,
        description="输入 token 定价（每百万；chat 输入与 embeddings/rerank 全量均按此计）",
    )
    output_price_per_mtok: Decimal | None = Field(
        None, ge=0, le=NUMERIC_12_6_MAX, description="输出 token 定价（每百万，仅生成类）"
    )
    cached_input_price_per_mtok: Decimal | None = Field(
        None, ge=0, le=NUMERIC_12_6_MAX, description="缓存命中输入定价（每百万）"
    )
    stt_price_per_second: Decimal | None = Field(
        None,
        ge=0,
        le=NUMERIC_12_6_MAX,
        description="STT 按秒定价（元/秒；transcriptions/translations 计费用），空=不计费",
    )
    image_tiers: list[dict] | None = Field(
        None,
        description="文生图按张×尺寸区间档定价表（[{until_edge: 最长边上界像素, price: 元/张}]，"
        "末档 until_edge 省略=无上界末档），空=不计费",
    )
    failover_enabled: bool = Field(True, description="失败切换开关（默认开；单成员路由退化行为与关闭一致）")
    failover_max_retries: int = Field(2, ge=0, le=INT32_MAX, description="切换次数上限（默认 2，共 3 次尝试）")
    bindings: list[CreateBindingSpec] = Field(
        default_factory=list, description="初始端点成员列表（可空，创建后可再绑）"
    )

    @field_validator("image_tiers")
    @classmethod
    def _check_image_tiers(cls, tiers: list[dict] | None) -> list[dict] | None:
        """档表入界校验（创建/更新两模型共用同一函数，见 _validate_image_tiers）。"""
        return _validate_image_tiers(tiers)


class UpdateRouteRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=255, description="对外模型名，不传则不改")
    model_type: str | None = Field(None, max_length=50, description="模型类别，不传则不改")
    description: str | None = Field(None, description="模型描述，不传则不改（空串=清空）")
    context_length: int | None = Field(
        None, gt=0, le=INT32_MAX, description="最大上下文长度（tokens），不传则不改；传 null=清空（未设置）"
    )
    tags: list[str] | None = Field(None, description="能力标签，不传则不改（传空数组=清空）")
    input_price_per_mtok: Decimal | None = Field(
        None,
        ge=0,
        le=NUMERIC_12_6_MAX,
        description="输入 token 定价（每百万；chat 输入与 embeddings/rerank 全量均按此计），"
        "不传则不改；传 null=清空（不计费）",
    )
    output_price_per_mtok: Decimal | None = Field(
        None,
        ge=0,
        le=NUMERIC_12_6_MAX,
        description="输出 token 定价（每百万，仅生成类），不传则不改；传 null=清空（不计费）",
    )
    cached_input_price_per_mtok: Decimal | None = Field(
        None,
        ge=0,
        le=NUMERIC_12_6_MAX,
        description="缓存命中输入定价（每百万），不传则不改；传 null=清空（按全价计）",
    )
    stt_price_per_second: Decimal | None = Field(
        None,
        ge=0,
        le=NUMERIC_12_6_MAX,
        description="STT 按秒定价（元/秒），不传则不改；传 null=清空（不计费）",
    )
    image_tiers: list[dict] | None = Field(
        None,
        description="文生图按张×尺寸区间档定价表，不传则不改；传 null=清空（不计费）；"
        "传空数组按空表计（=不计费，与清空等效）",
    )
    failover_enabled: bool | None = Field(None, description="失败切换开关，不传则不改")
    failover_max_retries: int | None = Field(
        None, ge=0, le=INT32_MAX, description="切换次数上限，不传则不改；传 null=0（不切换）"
    )

    @field_validator("image_tiers")
    @classmethod
    def _check_image_tiers(cls, tiers: list[dict] | None) -> list[dict] | None:
        """档表入界校验（创建/更新两模型共用同一函数，见 _validate_image_tiers）。"""
        return _validate_image_tiers(tiers)


class UpsertBindingRequest(BaseModel):
    weight: int | None = Field(None, ge=1, le=INT32_MAX, description="协议内权重，不传则不改")
    priority: int | None = Field(None, le=INT32_MAX, description="优先级，不传则不改")
    enabled: bool | None = Field(None, description="成员开关，不传则不改")


class UpdateBindingRequest(BaseModel):
    weight: int | None = Field(None, ge=1, le=INT32_MAX, description="协议内权重，不传则不改")
    priority: int | None = Field(None, le=INT32_MAX, description="优先级，不传则不改")
