"""模型端点与连通性探测。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.model_endpoint import ModelEndpoint


class ModelEndpointOut(orm_schema(ModelEndpoint, exclude=["api_key"])):
    """来源端点视图：额外给出 ``upstream_type``（判定见 ORM 同名属性）。

    前端不必再按可空的 ``provider_name`` 猜来源——本地部署端点从不写该字段。
    """

    upstream_type: Literal["local", "external"] = Field(
        description="上游流向：local=本地部署投影，external=手工登记的外部端点"
    )


class ProxyEndpointOut(BaseModel):
    """API 网关（Proxyserver）接入地址（给前端展示给租户用户「API 该打到哪」）。"""

    base_url: str = Field(
        ...,
        description="API 网关接入基址（优先配置的宣告地址，否则按请求 Host 推导，最后回退 proxy_host:proxy_port 拼接）",
    )
    advertise_url_configured: bool = Field(
        ..., description="是否用了显式配置的宣告地址（false=按请求 Host 推导或回退拼接）"
    )


class EndpointProbeOut(BaseModel):
    """来源端点连通性探测结论（接入/编辑前置闸门与 /admin/endpoints/test 共用）。

    ``from_attributes`` 让探测服务返回的 ``EndpointProbeResult`` 直接 ``model_validate``，
    不必先 ``asdict`` 再解包——字段清单只在两个 dataclass/pydantic 定义处各写一次。
    """

    model_config = ConfigDict(from_attributes=True)

    endpoint_id: int | None = Field(
        None, description="探测的端点 ID（未传 endpoint_id、纯字段探测时为 null；审计 resource_id 取自这里）"
    )
    healthy: bool = Field(..., description="探测是否通过（模型清单存在该模型，或指定的推理请求成功）")
    url: str = Field(..., description="实际探测的模型清单或推理接口地址")
    status_code: int | None = Field(None, description="上游 HTTP 状态；连接失败/超时为 null")
    detail: str | None = Field(None, description="探测失败原因，包括上游响应摘要、模型清单校验或连接错误")
    elapsed_ms: int = Field(0, description="探测耗时（毫秒）")


class CreateEndpointItem(BaseModel):
    """登记的单个模型项（共享请求顶层的连接配置）。"""

    served_model: str = Field(..., min_length=1, max_length=255, description="上游模型名（如 gpt-4o）")
    name: str | None = Field(None, min_length=1, max_length=255, description="端点展示名；缺省=served_model")
    operations: list[str] | None = Field(
        None, description="可选探测操作，省略或空数组时只查模型清单；不参与网关运行时候选过滤"
    )


class CreateEndpointRequest(BaseModel):
    """登记入参：共享一份连接配置，收模型数组（1..100；单条录入即长度 1 的数组）。"""

    protocol: str = Field(
        ..., pattern="^(openai|anthropic)$", description="协议族：openai | anthropic（网关按协议族匹配端点）"
    )
    api_base: str = Field(..., min_length=1, max_length=512, description="转发基址（如 https://api.openai.com/v1）")
    api_key: str | None = Field(None, max_length=255, description="外部 API Key")
    provider_name: str | None = Field(None, max_length=100, description="供应商名（前端分组）")
    path: str | None = Field(
        None,
        max_length=255,
        description="协议端点子路径（不含版本根 /v1；可空，缺省按协议约定；api_base 需携带版本根）",
    )
    models: list[CreateEndpointItem] = Field(..., min_length=1, max_length=100, description="要登记的模型（1..100）")
    skip_probe: bool = Field(False, description="跳过连通性探测与成员资格校验，直接登记")


class UpdateEndpointRequest(BaseModel):
    api_base: str | None = Field(None, min_length=1, max_length=512, description="不传则不改")
    served_model: str | None = Field(None, min_length=1, max_length=255, description="不传则不改")
    name: str | None = Field(None, min_length=1, max_length=255, description="不传则不改")
    api_key: str | None = Field(None, max_length=255, description="不传则不改")
    provider_name: str | None = Field(None, max_length=100, description="不传则不改")
    path: str | None = Field(
        None,
        max_length=255,
        description="主面端点子路径（不含版本根 /v1）；不传则不改",
    )
    operations: list[str] | None = Field(None, description="可选探测操作，不传则不改，空数组改用模型清单")
    enabled: bool | None = Field(None, description="启用开关，不传则不改")
    health_status: str | None = Field(None, pattern="^(healthy|degraded|down)$", description="健康状态")
    skip_probe: bool = Field(False, description="连接配置变更时跳过连通性探测")


class TestEndpointRequest(BaseModel):
    """探测入参：任一项不传就回落 ``endpoint_id`` 那行的存储值（编辑弹窗不回传已存 Key）。"""

    operations: list[str] | None = Field(None, description="探测首个操作，不传沿用已存配置，无操作则查模型清单")
    endpoint_id: int | None = Field(None, description="已登记端点 ID；不传则全部字段由本次入参给出")
    protocol: str | None = Field(None, pattern="^(openai|anthropic)$", description="协议族；不传则用已存行的")
    api_base: str | None = Field(None, min_length=1, max_length=512, description="转发基址；不传则用已存行的")
    served_model: str | None = Field(None, min_length=1, max_length=255, description="上游模型名；不传则用已存行的")
    api_key: str | None = Field(None, max_length=255, description="外部 API Key；不传则用已存行的")
    path: str | None = Field(None, max_length=255, description="协议端点子路径；不传则用已存行的")


class FetchModelsRequest(BaseModel):
    """拉取上游模型清单入参：登记前的发现动作，全部字段由本次入参给出。

    不收 ``path``：它是主面路径，与清单地址（固定 ``{api_base}/models``）无关。
    """

    protocol: str = Field(..., pattern="^(openai|anthropic)$", description="协议族：openai | anthropic")
    api_base: str = Field(..., min_length=1, max_length=512, description="转发基址（如 https://api.openai.com/v1）")
    api_key: str | None = Field(None, max_length=255, description="外部 API Key")
