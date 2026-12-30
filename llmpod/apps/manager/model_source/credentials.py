"""按模型来源装配下载凭据。

API 不回显模型来源凭据。PlacementService 下发 ENSURE_MODEL 时才解密。
明文仅随 RPC 在内存中传递，不得写入 task.payload、task_event、节点本地表或日志。
"""

from __future__ import annotations

import logging

from llmpod.config.enums import ModelSource
from llmpod.core.secrets import decrypt

log = logging.getLogger(__name__)


def build_secrets(model) -> dict[str, str] | None:
    """按 ``model.source`` 把 ``source_auth_encrypted`` 解密装配成 secrets dict。

    返回 ``None`` 表示无凭证（HF / ModelScope public / local）。huggingface → ``{hf_token}``，
    modelscope → ``{modelscope_token}``。
    解密失败记 warning 并返回 None（不下发坏凭证，由 node 按 public 处理或失败）。
    """
    enc = getattr(model, "source_auth_encrypted", None)
    if not enc:
        return None
    try:
        plain = decrypt(enc)
    except ValueError as e:
        log.warning("build_secrets: 解密失败（model_id=%s）：%s", getattr(model, "id", "?"), e)
        return None
    if not plain:
        return None
    source = (getattr(model, "source", None) or "").lower()
    if ModelSource.is_hf_source(source):
        return {"hf_token": plain}
    if ModelSource.is_modelscope_source(source):
        return {"modelscope_token": plain}
    # 其他 source（oss）凭证形态尚未冻结，原样放 token（细分待定）。
    return {"token": plain}
