"""category → endpoint path 映射 + 适配器类别/协议声明 单测。"""

from __future__ import annotations

from llmpod.apps.manager.deployment.category import CATEGORY_PATHS, category_to_path
from llmpod.apps.manager.deployment.engine.mindie import MindIEAdapter
from llmpod.apps.manager.deployment.engine.sglang import SGLangAdapter
from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter


class TestCategoryPath:
    def test_known_categories(self):
        assert category_to_path("llm") == "chat/completions"
        assert category_to_path("embedding") == "embeddings"
        assert category_to_path("rerank") == "rerank"
        assert category_to_path("image") == "images/generations"
        assert category_to_path("stt") == "audio/transcriptions"
        assert category_to_path("tts") == "audio/speech"

    def test_unknown_category_returns_none(self):
        assert category_to_path("nope") is None

    def test_all_known_values_have_path(self):
        # CATEGORY_PATHS 的每个 key 都能解析到非 None
        for cat in CATEGORY_PATHS:
            assert category_to_path(cat) is not None


class TestAnthropicPath:
    def test_anthropic_generate_categories(self):
        assert category_to_path("llm", protocol="anthropic") == "messages"
        assert category_to_path("multimodal", protocol="anthropic") == "messages"

    def test_anthropic_pooling_categories_none(self):
        """embedding/rerank 无 anthropic 面——path=None（调用方不建该协议行）。"""
        assert category_to_path("embedding", protocol="anthropic") is None
        assert category_to_path("rerank", protocol="anthropic") is None
        # 生成类（is_generative 唯一定义处）全部有 anthropic path
        assert category_to_path("llm", protocol="anthropic") is not None
        assert category_to_path("multimodal", protocol="anthropic") is not None


class TestResponsesPath:
    def test_responses_generate_categories(self):
        assert category_to_path("llm", protocol="responses") == "responses"
        assert category_to_path("multimodal", protocol="responses") == "responses"

    def test_responses_pooling_categories_none(self):
        """embedding/rerank 无 responses 面——path=None（调用方不建该协议行）。"""
        assert category_to_path("embedding", protocol="responses") is None
        assert category_to_path("rerank", protocol="responses") is None

    def test_openai_default_protocol_unchanged(self):
        assert category_to_path("llm") == category_to_path("llm", protocol="openai")


class TestAdapterCategories:
    def test_vllm_supports_llm(self):
        # VLLMAdapter v1 声明支持 llm（embedding 将来 --runner pooling）
        assert "llm" in VLLMAdapter.supported_categories

    def test_supported_categories_is_list_of_str(self):
        assert isinstance(VLLMAdapter.supported_categories, list)
        assert all(isinstance(c, str) for c in VLLMAdapter.supported_categories)


class TestAdapterProtocols:
    def test_generate_model_gets_all_protocols(self):
        """vLLM/SGLang 生成类模型同时暴露 openai + anthropic + responses 面。"""
        for adapter in (VLLMAdapter, SGLangAdapter):
            assert adapter.protocols_for("llm") == ["openai", "anthropic", "responses"]
            assert adapter.protocols_for("multimodal") == ["openai", "anthropic", "responses"]

    def test_pooling_model_extra_protocols_stripped(self):
        """embedding/rerank 只有 openai 面（引擎无 anthropic/responses pooling 兼容层）。"""
        for adapter in (VLLMAdapter, SGLangAdapter):
            assert adapter.protocols_for("embedding") == ["openai"]
            assert adapter.protocols_for("rerank") == ["openai"]

    def test_responses_floor_vllm(self):
        """vLLM responses 地板 0.15.0：低于不出面（面挂着也是永远 404 的空面）。

        边界证据见 VLLMAdapter.protocol_floors 注释（tag 逐版核验 + 镜像复核 + 真机）。
        """
        assert VLLMAdapter.protocols_for("llm", "0.14.1") == ["openai", "anthropic"]
        assert VLLMAdapter.protocols_for("llm", "0.15.0") == ["openai", "anthropic", "responses"]
        assert VLLMAdapter.protocols_for("llm", "0.34.0") == ["openai", "anthropic", "responses"]
        # 版本未知（未显式选 image_tag）：不猜测、保守出面，由上游 404 反馈
        assert VLLMAdapter.protocols_for("llm") == ["openai", "anthropic", "responses"]

    def test_responses_floor_sglang(self):
        """SGLang responses 地板 0.5.1（tag 源码核验；未真机，见适配器注释）。"""
        assert SGLangAdapter.protocols_for("llm", "0.5.0") == ["openai", "anthropic"]
        assert SGLangAdapter.protocols_for("llm", "0.5.1") == ["openai", "anthropic", "responses"]

    def test_floor_does_not_apply_to_other_protocols(self):
        """地板只门控声明了的协议：anthropic 无地板，旧版本部署照常出面。"""
        assert "anthropic" in VLLMAdapter.protocols_for("llm", "0.10.0")
        assert VLLMAdapter.protocol_floors.get("anthropic") is None

    def test_mindie_openai_only(self):
        """MindIE 仅 openai 面：编排器据此只建 openai 端点行（编排端点投影的既定口径）。

        只断言 llm——MindIE fail-closed 只声明 llm（multimodal 等类别在
        validate_category 就被拒，到不了 protocols_for 的端点投影）。
        """
        assert MindIEAdapter.protocols_for("llm") == ["openai"]
