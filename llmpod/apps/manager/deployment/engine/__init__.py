"""引擎注册表。"""

from __future__ import annotations

from llmpod.apps.manager.deployment.engine.base import EngineAdapter
from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter
from llmpod.apps.manager.deployment.engine.vllm_omni import VLLMOmniAdapter
from llmpod.apps.manager.deployment.engine.sglang import SGLangAdapter
from llmpod.apps.manager.deployment.engine.llamacpp import LlamaCppAdapter
from llmpod.apps.manager.deployment.engine.mindie import MindIEAdapter
from llmpod.core.exceptions import LLMPodValidationError

# engine 名 → 适配器类
_REGISTRY: dict[str, type[EngineAdapter]] = {
    "vllm": VLLMAdapter,
    "vllm-omni": VLLMOmniAdapter,
    "sglang": SGLangAdapter,
    "llamacpp": LlamaCppAdapter,
    "mindie": MindIEAdapter,
}

# engine 名 → 品牌展示名（仅前端展示；机器值/落库值仍用注册键）
_DISPLAY_NAMES: dict[str, str] = {
    "vllm": "vLLM",
    "vllm-omni": "vLLM-Omni",
    "sglang": "SGLang",
    "llamacpp": "llama.cpp",
    "mindie": "MindIE",
}


def display_name(engine: str) -> str:
    """引擎展示名；未注册/历史值原样返回。"""
    return _DISPLAY_NAMES.get(engine, engine)


def get_adapter(engine: str) -> EngineAdapter:
    """按引擎名取适配器实例（每次新建，无状态）。

    ``engine_name`` 由注册表注入（= 注册键）：它是 image_catalog 的引擎键，注册表已经是
    「引擎名」的唯一定义处，适配器再自报一个字符串就会漂移。
    """
    cls = _REGISTRY.get(engine)
    if cls is None:
        raise LLMPodValidationError(f"不支持的引擎: {engine}（已注册: {list(_REGISTRY)}）")
    adapter = cls()
    adapter.engine_name = engine
    return adapter


def registered_engines() -> list[str]:
    return list(_REGISTRY)


__all__ = [
    "EngineAdapter",
    "VLLMAdapter",
    "VLLMOmniAdapter",
    "SGLangAdapter",
    "LlamaCppAdapter",
    "MindIEAdapter",
    "get_adapter",
    "registered_engines",
    "display_name",
]
