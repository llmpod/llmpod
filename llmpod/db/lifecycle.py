"""统一数据库生命周期管理：init_all_dbs / close_all_dbs。"""

from __future__ import annotations

from llmpod.config.settings import Settings
from llmpod.db.pg import close_pg, init_pg
from llmpod.db.redis import close_redis, init_redis


async def init_all_dbs(settings: Settings):
    """依次初始化 PostgreSQL 和 Redis。"""
    await init_pg(settings)
    await init_redis(settings)


async def close_all_dbs():
    """在关闭时释放所有数据库连接。"""
    await close_pg()
    await close_redis()
