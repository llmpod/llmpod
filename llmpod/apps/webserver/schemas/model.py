"""模型管理与节点副本。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from llmpod.apps.manager.deployment.feasibility import FeasibilityReport
from llmpod.apps.manager.deployment.models import NodeModel
from llmpod.apps.manager.model_source import ModelFiles
from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.models.model import Model

ModelOut: type[BaseModel] = orm_schema(Model, exclude=["source_auth_encrypted"])


class ModelListItemOut(ModelOut):
    """模型列表项：额外给出已下载该模型的节点数量。"""

    node_count: int = Field(0, description="已下载该模型的节点数量（NodeModel.status=present）")


class ModelNodeCopyOut(orm_schema(NodeModel, exclude=["model_id", "status", "created_at"])):
    """模型在某节点上的副本视图（``node_model`` 行 + 关联节点的展示信息）。

    ``status`` 列在此改名 ``model_status``：与 ``node_status``（节点在线状态）并排
    出现，原名会让两端语义混淆；``model_id``/``created_at`` 对该视图无信息量，排除。
    """

    model_status: str = Field(
        ..., description="节点回报的模型状态：absent | downloading | verifying | present | failed"
    )
    hostname: str | None = Field(default=None, description="节点主机名（节点行缺失为 None）")
    ip: str | None = Field(default=None, description="节点 IP（节点行缺失为 None）")
    node_status: str | None = Field(
        default=None, description="节点在线状态：online | offline | maintenance | busy | drained（节点行缺失为 None）"
    )


class InspectModelRequest(BaseModel):
    source: str = Field(..., description="来源：huggingface | modelscope | oss | local | node")
    source_url: str = Field(
        ...,
        description="来源地址：Hugging Face / ModelScope 仓库（repo id 或 URL）、对象存储文件地址、管理端本地路径，或节点上的绝对目录",
    )
    node_id: str | None = Field(None, description="节点ID：source=node 时必填，指定目录所在节点")
    revision: str | None = Field(None, description="版本/commit-hash（HF 默认 main；ModelScope 默认 master）")
    context_size: int | None = Field(
        None, description="最大上下文长度（Token）；不填时不计入 KV cache 需求，估算可能偏低"
    )
    cluster_id: int | None = Field(None, description="集群 ID：传入则只评估该集群（模拟部署预检）；不传则全局扫描")
    # —— 用户覆盖（覆盖优先于探测值，用于纠正自动识别错误 / 补 OSS、local 探不到的类别）——
    # 不传（None）则探测值兜底；覆盖同时反映在回显 files 与 feasibility 入参。仅本次预览，不落库。
    size_gb: float | None = Field(
        None,
        description="权重大小（GB）；不填时使用探测结果，探测不到时可在此指定",
    )
    model_type: str | None = Field(
        None,
        description="模型类别：llm、embedding、rerank、image、stt、tts 或 multimodal；不填时使用探测结果",
    )
    model_format: str | None = Field(
        None,
        description="模型格式，如 safetensors、gguf、pytorch 或 onnx；不填时使用探测结果",
    )


class CreateModelRequest(BaseModel):
    name: str = Field(..., description="模型显示名")
    source: str = Field(
        ..., description="来源：huggingface | modelscope | oss | local | node（上传落地的模型标 local）"
    )
    source_url: str = Field(
        ..., description="来源地址（HF/ModelScope repo id 或 URL / OSS 直链 / manager 本地路径 / 节点绝对目录）"
    )
    node_id: str | None = Field(None, description="节点ID：source=node 时必填，模型权重绑定该节点目录")
    revision: str | None = Field(None, description="版本/commit-hash（HF 默认 main；ModelScope 默认 master）")
    source_auth: str | None = Field(
        None, description="模型来源凭证，如 Hugging Face Token / ModelScope Access Token；加密保存且不会在响应中返回"
    )
    model_type: str = Field(
        "llm",
        description="模型类别：llm、embedding、rerank、image、stt、tts 或 multimodal",
    )
    files: ModelFiles = Field(
        default_factory=ModelFiles,
        description="模型源探测结果；不填时只保存基础信息",
    )


class UploadResult(BaseModel):
    path: str = Field(..., description="上传暂存目录，可用作本地模型的来源地址")
    files: list[str] = Field(default_factory=list, description="已落地的文件名清单")


class InspectResponse(BaseModel):
    """inspect 响应：文件识别 + 可部署性检测（可选）。"""

    files: ModelFiles = Field(..., description="模型源识别结果（文件事实 + 身份标记 + suggested_type）")
    feasibility: FeasibilityReport | None = Field(
        None, description="可部署性检测（?feasibility=true 时附；best-effort，失败为 None）"
    )


class ValidateManifestRequest(BaseModel):
    """validate-manifest 请求：纯文件清单（名 + 大小，文件还不在盘上）。

    复用 ``apps/manager/model_source/manifest`` 的纯函数做上传前预校验，
    与上传层解耦（上传层零模型知识），模型语义预检由前端编排三步调用。
    """

    files: list["ValidateManifestFile"] = Field(..., min_length=1, description="待上传文件声明清单")


class ValidateManifestFile(BaseModel):
    """声明清单中的一个文件（名 + 大小）。"""

    name: str = Field(..., description="文件名（含扩展名）")
    size: int = Field(..., description="文件大小（字节）")


class ValidateManifestWarning(BaseModel):
    """一条预校验提示。"""

    code: str = Field(..., description="提示码（见规则表）")
    message: str = Field(..., description="可读说明，前端直接展示")
    severity: str = Field(..., description="fatal（应阻止继续）| warn（提示可继续）| info")
    file: str | None = Field(default=None, description="关联文件名，无具体文件为 null")


class ValidateManifestResponse(BaseModel):
    """validate-manifest 响应：warnings 清单（按规则优先级排序）。"""

    warnings: list[ValidateManifestWarning] = Field(default_factory=list, description="预校验提示清单")


class UpdateModelRequest(BaseModel):
    """更新模型（全可选 PATCH 语义）：覆盖探测结果 / 补全单文件缺字段。

    nullable 列（architecture/format/quantization/hash/source/source_url/source_subpath）
    显式传 null 视为清除该字段；NOT NULL 列（name/model_type/is_moe/is_vision/
    source_kind/hash_mode）传 null 会被忽略（handler 不写入，避免 IntegrityError→500）。
    """

    name: str | None = Field(None, description="模型显示名；不传则不修改")
    model_type: str | None = Field(
        None, description="类别：llm|embedding|rerank|image|stt|tts|multimodal；不传则不修改"
    )
    architecture: str | None = Field(None, description="模型架构；不传则不修改")
    is_moe: bool | None = Field(None, description="是否 MoE；不传则不修改")
    is_vision: bool | None = Field(None, description="是否视觉模型；不传则不修改")
    size_gb: float | None = Field(None, description="权重大小（GB）；不传则不修改")
    download_size_gb: float | None = Field(None, ge=0, description="下载文件总大小（GiB）")
    ngram_table_gb: float | None = Field(
        None,
        description="n-gram 嵌入表大小（GB，Qwen4Exp PLE 表；显存预算按 size_gb − 本值折算）；不传则不修改",
    )
    format: str | None = Field(None, description="格式：safetensors|gguf|pytorch；不传则不修改")
    quantization: str | None = Field(None, description="量化方案：awq|gptq|q4_k_m|none；不传则不修改")
    num_layers: int | None = Field(None, description="层数（KV 估算与逐层 offload 用）；不传则不修改")
    kv_layers: int | None = Field(None, description="有 KV cache 的层数（混合线性注意力模型少于层数）；不传则不修改")
    num_attention_heads: int | None = Field(None, description="attention head 数（TP 整除校验用）；不传则不修改")
    num_kv_heads: int | None = Field(None, description="KV head 数；不传则不修改")
    head_dim: int | None = Field(None, description="每 head 维度；不传则不修改")
    max_context: int | None = Field(
        None, gt=0, description="模型自带上下文上限（正整数；0/负数会让推荐上下文归零）；不传则不修改"
    )
    needs_trust_remote_code: bool | None = Field(
        None, description="是否带自定义代码（需 --trust-remote-code）；不传则不修改"
    )
    hash: str | None = Field(None, description="权重哈希；不传则不修改")
    source: str | None = Field(None, description="来源：huggingface|modelscope|oss|local；不传则不修改")
    source_url: str | None = Field(None, description="来源地址（HF/ModelScope repo id 或 URL）；不传则不修改")
    source_kind: str | None = Field(
        None, description="盘上布局：unknown|single_gguf|gguf_shards|transformers_folder|diffusers_folder；不传则不修改"
    )
    source_subpath: str | None = Field(None, description="多 variant 仓选变体子路径；不传则不修改")
    mmproj_file: str | None = Field(
        None, description="视觉投影器文件（repo 相对路径，如 mmproj-F16.gguf）；不传则不修改"
    )
    revision: str | None = Field(
        None, description="版本/commit-hash（HF 默认 main；ModelScope 默认 master）；不传则不修改"
    )
    hash_mode: str | None = Field(None, description="hash 释读方式：none|revision|etag|sha256；不传则不修改")
    source_auth: str | None = Field(
        None,
        description="来源凭证明文（如 HF Token / ModelScope Access Token）；传字符串=设置（加密入库），传 null=清除，不传=不改",
    )


class ModelDeleteData(BaseModel):
    """删除模型回执（连带清盘仅限平台生成的目录，远程仅删库）。"""

    model_id: int = Field(..., description="模型ID")
    deleted: bool = Field(True, description="删除是否生效")
    purged_dir: str | None = Field(None, description="连带清理的盘上目录（未清理为 None）")
    purged_dirs: list[str] = Field(
        default_factory=list,
        description="连带清理的全部盘上目录（仅平台上架的 upload 产物；purged_dir 为首个，兼容旧字段）",
    )


class DeleteModelNodeRequest(BaseModel):
    """删除节点副本：``delete_files=false`` 仅移除平台记录，磁盘文件保留。"""

    delete_files: bool = Field(False, description="true=删除节点上的模型目录并移除记录；false=仅移除记录（磁盘保留）")


class ModelNodeDeleteData(BaseModel):
    """删除节点副本回执。"""

    model_id: int = Field(..., description="模型ID")
    node_id: str = Field(..., description="节点ID")
    delete_files: bool = Field(..., description="是否请求删除磁盘文件")
    files_removed: bool = Field(False, description="节点是否已确认删除文件")
