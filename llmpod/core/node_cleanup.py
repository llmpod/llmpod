"""在线注销时管理端与节点约定的可选清理范围和实际结果。"""

from pydantic import BaseModel, ConfigDict, Field, StrictBool

UDOCKER_CLEANUP = "udocker_cleanup"
UDOCKER_PURGE = "udocker_purge"
DOCKER_CLEANUP = "docker_cleanup"


class NodeCleanup(BaseModel):
    """在线注销时额外授权的清理范围。模型目录由管理端从该节点的分发记录中提取。"""

    model_config = ConfigDict(extra="forbid")

    node_id: str = Field(min_length=1)
    model_dirs: dict[int, str] | None = None
    protected_dirs: list[str] = Field(default_factory=list)
    images: StrictBool = False
    purge: StrictBool = False

    def required_capability(self, *, docker: bool) -> str:
        if docker:
            return DOCKER_CLEANUP
        return UDOCKER_PURGE if self.purge else UDOCKER_CLEANUP


class NodeCleanupReport(BaseModel):
    models_removed: int = Field(default=0, ge=0)
    models_retained: int = Field(default=0, ge=0)
    images_removed: int = Field(default=0, ge=0)
    images_retained: int = Field(default=0, ge=0)
    warnings: list[str] = Field(default_factory=list)


class UninstallAck(BaseModel):
    cleaned: StrictBool
    cleanup: NodeCleanupReport | None = None
