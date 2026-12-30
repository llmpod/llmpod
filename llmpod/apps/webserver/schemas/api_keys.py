"""API Key 管理。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.apps.webserver.schemas.request import INT32_MAX, INT64_MAX, NUMERIC_20_6_MAX
from llmpod.models.api_key import ApiKey


class ApiKeyOut(orm_schema(ApiKey, exclude=["key_plaintext_encrypted"])):
    """API Key 视图：``plaintext`` 直接回显完整明文。

    网关鉴权用 key_hash，不依赖明文；但管理/租户控制台（在线调试、复制凭据）
    需要可用凭据，按普通凭据材料的口径管理（与密码不同：Key 本就设计为用户侧
    可复制保存），不做脱敏。
    """

    plaintext: str = Field(default="", description="Key 完整明文")


class ApiKeyCreatedOut(BaseModel):
    """Key 签发响应：Key 视图 + 完整明文（顶层字段便于签发方直接取用）。"""

    api_key: ApiKeyOut
    plaintext: str = Field(..., description="Key 完整明文（与列表/详情回显内容一致）")


class CreateApiKeyRequest(BaseModel):
    tenant_id: int | None = Field(
        None, ge=1, description="所属租户ID（空=平台直发 Key，跳过租户授权校验；0 不是合法值）"
    )
    name: str = Field(..., min_length=1, max_length=128, description="Key 显示名")
    allowed_models: list[str] = Field(
        default_factory=list, description="允许调用的模型别名列表（缺省/空=全部模型可用）"
    )
    rpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="每分钟请求数上限（空=不限）")
    tpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="每分钟 token 上限（空=不限）")
    total_token_quota: int | None = Field(None, gt=0, le=INT64_MAX, description="Key 总 token 配额（空=不限）")
    model_token_quotas: dict[str, int] | None = Field(None, description="按模型的 token 配额映射")
    budget_limit: Decimal | None = Field(None, ge=0, le=NUMERIC_20_6_MAX, description="Key 预算上限（元，空=不限）")
    expires_at: datetime | None = Field(None, description="过期时间（空=永不过期）")


class UpdateApiKeyRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128, description="不传则不修改")
    allowed_models: list[str] | None = Field(
        None, description="不传则不修改（重新走可用模型校验；传空列表=清空为全部模型可用）"
    )
    rpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="不传则不修改；传 null=清空（不限）")
    tpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="不传则不修改；传 null=清空（不限）")
    total_token_quota: int | None = Field(None, gt=0, le=INT64_MAX, description="不传则不修改；传 null=清空（不限）")
    model_token_quotas: dict[str, int] | None = Field(None, description="不传则不修改")
    budget_limit: Decimal | None = Field(
        None, ge=0, le=NUMERIC_20_6_MAX, description="不传则不修改；传 null=清空（不限）"
    )
    expires_at: datetime | None = Field(None, description="不传则不修改；传 null=清空（永不过期）")


class CreateTenantKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128, description="Key 显示名")
    allowed_models: list[str] = Field(
        default_factory=list,
        description="允许调用的模型别名（缺省/空=本租户全部可用模型；填了则需 ⊆ 本租户可用模型，平台封禁的模型不可填）",
    )
    rpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="每分钟请求数上限（空=不限）")
    tpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="每分钟 token 上限（空=不限）")
    total_token_quota: int | None = Field(None, gt=0, le=INT64_MAX, description="Key 总 token 配额（空=不限）")
    model_token_quotas: dict[str, int] | None = Field(None, description="按模型的 token 配额映射")
    budget_limit: Decimal | None = Field(None, ge=0, le=NUMERIC_20_6_MAX, description="Key 预算上限（元，空=不限）")
    expires_at: datetime | None = Field(None, description="过期时间（空=永不过期）")


class UpdateTenantKeyRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128, description="不传则不修改")
    allowed_models: list[str] | None = Field(
        None, description="不传则不修改（重新走可用模型校验；传空列表=清空为本租户全部可用模型）"
    )
    rpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="不传则不修改；传 null=清空（不限）")
    tpm_limit: int | None = Field(None, gt=0, le=INT32_MAX, description="不传则不修改；传 null=清空（不限）")
    total_token_quota: int | None = Field(None, gt=0, le=INT64_MAX, description="不传则不修改；传 null=清空（不限）")
    model_token_quotas: dict[str, int] | None = Field(None, description="不传则不修改")
    budget_limit: Decimal | None = Field(
        None, ge=0, le=NUMERIC_20_6_MAX, description="不传则不修改；传 null=清空（不限）"
    )
    expires_at: datetime | None = Field(None, description="不传则不修改；传 null=清空（永不过期）")
