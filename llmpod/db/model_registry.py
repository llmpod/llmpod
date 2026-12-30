"""初始化数据库和生成迁移时统一注册 PostgreSQL 模型。"""

from sqlalchemy import MetaData

from llmpod.db.base import Base


def register_models() -> MetaData:
    """显式加载各业务的表定义，普通数据库连接和节点本地库无需加载全量模型。"""
    import llmpod.models  # noqa: F401
    import llmpod.permission.models  # noqa: F401
    import llmpod.apps.manager.benchmark.models  # noqa: F401
    import llmpod.apps.manager.deployment.models  # noqa: F401
    import llmpod.apps.manager.nodes.models  # noqa: F401
    import llmpod.apps.manager.tasks.task  # noqa: F401
    import llmpod.apps.manager.tasks.task_event  # noqa: F401
    import llmpod.apps.proxyserver.models.balance_hold  # noqa: F401
    import llmpod.apps.proxyserver.models.voice_mapping  # noqa: F401
    import llmpod.apps.webserver.models.metric_engine_rollup  # noqa: F401
    import llmpod.apps.webserver.models.metric_rollup  # noqa: F401
    import llmpod.apps.webserver.models.user  # noqa: F401

    return Base.metadata
