"""Small, bounded control RPCs. Never accept a host, port or arbitrary URL."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def engine_health_path(engine_type: str) -> str:
    """MindIE 业务口没有 /health，启动、控制 RPC 和网关使用同一就绪路径。"""
    return "/v1/models" if engine_type == "mindie" else "/health"


class EngineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_id: str = Field(min_length=1, max_length=64)
    operation: Literal["health", "models", "metrics", "sleep", "wake_up"]


class EngineResponse(BaseModel):
    status: int
    body: str
