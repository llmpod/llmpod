"""operation 常量契约：值钉死 + 全链登记对账。

防「改了一处漏一处」：operation 是路由声明 → 适配器索引 → 引擎声明 → 落账/计费/
亲和全程贯穿的标识。本测试把四个消费面的取值域对齐到同一张表，任何一面新增
操作都必须进 ``llmpod.config.operations``（否则这里红）。
"""

from __future__ import annotations

from llmpod.apps.manager.deployment.engine import get_adapter as get_engine_adapter
from llmpod.apps.manager.deployment.engine import registered_engines
from llmpod.apps.proxyserver.protocol import ADAPTERS
from llmpod.config.operations import (
    ALL_OPERATIONS,
    GENERATIVE_OPERATIONS,
    IMAGE_OPERATIONS,
    INPUT_ONLY_OPERATIONS,
    NO_SESSION_OPERATIONS,
    OPENAI_AUDIO_SPEECH,
    OPENAI_AUDIO_TRANSCRIPTIONS,
    OPENAI_AUDIO_TRANSLATIONS,
    OPENAI_CHAT,
    OPENAI_EMBEDDINGS,
    OPENAI_IMAGES_EDITS,
    OPENAI_IMAGES_GENERATIONS,
    OPENAI_MODELS,
    OPENAI_RESPONSES,
    OPENAI_RERANK,
    OPERATION_RENAMES,
    TRANSCRIPTION_OPERATIONS,
)


def test_operation_values_pinned():
    """标识值快照：外部契约（request_log 落库值、指标 label），改动即破坏存量。"""
    assert OPENAI_CHAT == "openai.chat"
    assert OPENAI_RESPONSES == "openai.responses"
    assert OPENAI_EMBEDDINGS == "openai.embeddings"
    assert OPENAI_RERANK == "openai.rerank"
    # 多模态面（Omni 首批）：两段式，面段下划线复合（count_tokens 先例）
    assert OPENAI_AUDIO_SPEECH == "openai.audio_speech"
    assert OPENAI_AUDIO_TRANSCRIPTIONS == "openai.audio_transcriptions"
    assert OPENAI_AUDIO_TRANSLATIONS == "openai.audio_translations"
    assert OPENAI_IMAGES_GENERATIONS == "openai.images_generations"
    assert OPENAI_IMAGES_EDITS == "openai.images_edits"


def test_operation_shape_two_segments():
    """命名规约：恒两段（家族.面），家族段必须是已知协议家族。"""
    known_families = {"openai", "anthropic"}
    for operation in ALL_OPERATIONS:
        head, _, face = operation.partition(".")
        assert head in known_families, operation
        assert face, operation
        assert "." not in face, operation  # 面段内不得再出现点（恒两段的完整约束）


def test_group_members_declared():
    """语义分组的成员必须都在全集内，且全集被各分组完全划分。"""
    for group in (
        GENERATIVE_OPERATIONS,
        INPUT_ONLY_OPERATIONS,
        TRANSCRIPTION_OPERATIONS,
        IMAGE_OPERATIONS,
        tuple(NO_SESSION_OPERATIONS),
    ):
        for operation in group:
            assert operation in ALL_OPERATIONS, operation
    covered = (
        set(GENERATIVE_OPERATIONS)
        | set(INPUT_ONLY_OPERATIONS)
        | set(TRANSCRIPTION_OPERATIONS)
        | set(IMAGE_OPERATIONS)
        | set(NO_SESSION_OPERATIONS)
    )
    assert covered == set(ALL_OPERATIONS)


def test_renames_target_new_values():
    """回填映射的目标值必须是当前常量，历史值不得与新值重叠。"""
    current = set(ALL_OPERATIONS) | {OPENAI_MODELS}
    assert set(OPERATION_RENAMES.values()) <= current
    assert not current & set(OPERATION_RENAMES)


def test_adapters_cover_all_operations():
    """每个操作常量都有适配器；适配器注册表无表外值。"""
    assert set(ADAPTERS) == set(ALL_OPERATIONS)


def test_engine_operations_within_vocabulary():
    """引擎 supported_operations 只能声明词表内的操作（引擎面不产 openai 家族
    的 responses/messages 面——那两面对应 ModelEndpoint.protocol 端点行，不在
    operations 词表之外另造值）。"""
    for engine in registered_engines():
        adapter = get_engine_adapter(engine)
        for operation in adapter.supported_operations:
            assert operation in ALL_OPERATIONS, f"{engine}: {operation}"


def test_adapter_protocols_are_families():
    """适配器 protocol 属性恒为两族之一：responses 是 openai 族的面（候选过滤按
    行声明的承接面判，族属性不再承载 responses——三值枚举已废）。"""
    families = {"openai", "anthropic"}
    for adapter in ADAPTERS.values():
        assert adapter.protocol in families, f"{type(adapter).__name__}: {adapter.protocol}"


def test_engine_protocols_are_families():
    """引擎 supported_protocols 恒为两族子集（responses 不再是族——生成类的
    responses 面由 faces_for 写入 openai 族行的 operations）。"""
    families = {"openai", "anthropic"}
    for engine in registered_engines():
        adapter = get_engine_adapter(engine)
        for protocol in adapter.supported_protocols:
            assert protocol in families, f"{engine}: {protocol}"


def test_faces_for_matches_protocol_declared():
    """faces_for 的输出族段必须与入参族一致（operations 数组「族段==行 protocol」
    契约的投影侧保证）。"""
    for engine in registered_engines():
        adapter = get_engine_adapter(engine)
        for family in ("openai", "anthropic"):
            for operation in adapter.faces_for(family, "llm"):
                assert operation.split(".", 1)[0] == family, f"{engine}: {operation}"
