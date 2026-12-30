"""网关计量与管理端预算重置共用的单把 API Key 配额键。"""


def quota_key(key_id: int) -> str:
    """Key 总量档计数器键（reset_budget 删计数器与 precheck/settle 共用）。"""
    return f"llmpod:quota:key:{key_id}"


def quota_keymodel_key(key_id: int, model: str) -> str:
    """Key×模型档计数器键。"""
    return f"llmpod:quota:keymodel:{key_id}:{model}"


def quota_keymodel_prefix(key_id: int) -> str:
    """Key×模型档的 scan 前缀（重置时批量发现该 Key 的所有分桶键）。"""
    return quota_keymodel_key(key_id, "*")
