"""用独立解释器验证服务的导入边界，避免 pytest 收集时的模块缓存干扰。"""

import subprocess
import sys


def test_shared_modules_do_not_load_apps():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from llmpod.services.version_service import official_image_ref
from llmpod.services.model_block_service import active_blocked_route_ids
from llmpod.services.cluster_access import validate_cluster
from llmpod.services.api_key_service import reset_budget

loaded = [name for name in sys.modules if name.startswith("llmpod.apps.")]
assert not loaded, loaded
""",
        ],
        check=True,
        timeout=30,
    )


def test_serving_lookup_does_not_load_manager_runtime():
    """网关可独立查部署主分片，无需启动 Manager 的编排和调度。"""
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from llmpod.apps.manager.deployment.serving import resolve_serving_heads

loaded = {"llmpod.apps.manager.app", "llmpod.apps.manager.deployment.orchestrator",
          "llmpod.apps.webserver.app"} & sys.modules.keys()
assert not loaded, loaded
""",
        ],
        check=True,
        timeout=30,
    )


def test_permission_constants_do_not_load_database():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from llmpod.permission.permissions import CLUSTER_READ
assert "sqlalchemy" not in sys.modules
assert "llmpod.models" not in sys.modules
assert "llmpod.permission.models" not in sys.modules
""",
        ],
        check=True,
        timeout=30,
    )


def test_service_package_exports():
    import llmpod.services as services

    for name in services.__all__:
        assert callable(getattr(services, name))


def test_core_submodule_does_not_load_unrelated_exports():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from llmpod.core.quota_keys import quota_key

loaded = {"llmpod.core.security", "llmpod.core.exceptions", "llmpod.core.logging"} & sys.modules.keys()
assert not loaded, loaded
""",
        ],
        check=True,
        timeout=30,
    )


def test_core_package_exports():
    from llmpod import core
    from llmpod.core import exceptions, logging, security

    for module, names in (
        (security, ("hash_password", "verify_password", "create_token", "hash_token")),
        (
            exceptions,
            (
                "LLMPodError",
                "ConfigError",
                "AuthError",
                "PermissionDenied",
                "NotFound",
                "Conflict",
                "LLMPodValidationError",
            ),
        ),
        (logging, ("setup_logging",)),
    ):
        for name in names:
            assert name in core.__all__
            assert getattr(core, name) is getattr(module, name)


def test_utils_do_not_load_project_layers():
    """工具模块可以独立导入，避免经包级导出引入项目依赖。"""
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib
import pkgutil
import sys
import llmpod.utils

for module in pkgutil.walk_packages(llmpod.utils.__path__, "llmpod.utils."):
    importlib.import_module(module.name)
loaded = [name for name in sys.modules if name.startswith("llmpod.") and name.split(".")[1] != "utils"]
assert not loaded, loaded
""",
        ],
        check=True,
        timeout=30,
    )
