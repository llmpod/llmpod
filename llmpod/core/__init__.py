"""按需加载核心层的包级接口，避免基础模块连带导入认证和日志依赖。"""

from importlib import import_module

_EXPORTS = {
    "hash_password": "security",
    "verify_password": "security",
    "create_token": "security",
    "hash_token": "security",
    "LLMPodError": "exceptions",
    "ConfigError": "exceptions",
    "AuthError": "exceptions",
    "PermissionDenied": "exceptions",
    "NotFound": "exceptions",
    "Conflict": "exceptions",
    "LLMPodValidationError": "exceptions",
    "setup_logging": "logging",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{module}", __name__), name)
