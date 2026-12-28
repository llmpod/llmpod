"""Small, bounded control RPCs. Never accept a host, port or arbitrary URL."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


MINDIE_METRICS_OFFSET = 2
AUDIO_TRUNCATED = "x-audio-truncated"
AUDIO_INPUT_TOKENS = "x-vllm-omni-input-tokens"
AUDIO_OUTPUT_TOKENS = "x-vllm-omni-output-tokens"
AUDIO_TOTAL_TOKENS = "x-vllm-omni-total-tokens"
AUDIO_RESPONSE_HEADERS = (AUDIO_TRUNCATED, AUDIO_INPUT_TOKENS, AUDIO_OUTPUT_TOKENS, AUDIO_TOTAL_TOKENS)


def engine_health_path(engine_type: str) -> str:
    """MindIE 业务口没有 /health，启动、控制 RPC 和网关使用同一就绪路径。"""
    return "/v1/models" if engine_type == "mindie" else "/health"


class EngineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: str = Field(min_length=1, max_length=64)
    operation: Literal["health", "models", "metrics"]


class EngineResponse(BaseModel):
    status: int
    body: str
