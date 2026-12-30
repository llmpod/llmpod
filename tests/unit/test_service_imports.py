"""用独立解释器验证服务的导入边界，避免 pytest 收集时的模块缓存干扰。"""

import subprocess
import sys


def test_shared_services_do_not_load_apps():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from llmpod.services.version_service import parse_version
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


def test_service_package_exports():
    import llmpod.services as services

    for name in services.__all__:
        assert callable(getattr(services, name))
