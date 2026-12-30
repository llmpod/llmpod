"""推理镜像目录与引擎能力。"""

from __future__ import annotations

from pydantic import BaseModel, Field



class ImageEntryOut(BaseModel):
    """镜像目录条目（手写 pydantic：catalog 非 ORM）。"""

    id: str = Field(description="镜像条目 ID")
    engine: str
    arch: str
    gpu_model: list[str] = Field(default_factory=list, description="GPU 型号 glob（fnmatch Gpu.name）")
    driver: str | None = Field(None, description="驱动版本区间，如 >=570 / >=530,<570")
    engine_version: str | None = Field(None, description="引擎版本")
    image: str = Field(description="镜像地址")
    default: bool = False
    params: dict = Field(default_factory=dict, description="额外启动参数，包含 args 和 env")
    categories: list[str] | None = Field(
        None, description="模型类别白名单；None=通用条目（不限类别），非空=仅这些类别可选（如 image 专属的 omni 镜像）"
    )
    notes: str = ""


class EngineOut(BaseModel):
    """推理引擎能力（遍历 adapter registry 合成）。"""

    engine: str = Field(description="引擎唯一标识")
    display_name: str
    supported_formats: list[str] = Field(default_factory=list, description="权重格式：safetensors / gguf")
    supported_gpu_archs: list[str] = Field(default_factory=list, description="软件栈：nvidia / cann / cpu")
    supported_categories: list[str] = Field(default_factory=list, description="模型类别：llm / embedding / ...")
    supported_parallel: list[str] = Field(default_factory=list, description="并行：tp / pp / ep")
    supports_multinode: bool = Field(True, description="是否支持多机部署")
    deployable: bool = Field(True, description="是否可用于部署")
    protected_flags: list[str] = Field(
        default_factory=list, description="系统保留的启动参数，extra_args 中的同名参数会被忽略"
    )
    memory_utilization_flag: str = Field(
        "", description="本引擎的显存占比 flag（如 --gpu-memory-utilization）；空=引擎无此 flag"
    )
    param_suggestions: list[dict] = Field(
        default_factory=list, description="推荐的部署参数，包含 name、hint、default 和 choices"
    )
    kv_cache_dtype_options: list[dict] = Field(
        default_factory=list,
        description="KV cache 精度选项；value 为空表示默认精度，空列表表示不可设置",
    )
    supports_model: bool | None = Field(
        None,
        description="是否支持指定模型；未提供 model_id 或无法判定时为 null",
    )
    unsupported_reason: str | None = Field(None, description="模型不受支持的原因")
