"""Alembic 运行环境。

两处与默认模板的差异，都是本项目的具体约束：

1. **异步引擎** —— `DATABASE_URL` 是 `postgresql+asyncpg://`（应用侧统一用它），
   同步引擎吃不下这个驱动前缀。用 `async_engine_from_config` + `run_sync`。

2. **`compare_type=True`** —— 默认关闭，于是 `String(64)` 改成 `String(128)`
   这类改动 autogenerate **看不见**，会静默漏迁移。代价是偶尔产生噪音 diff，
   但漏掉一次列类型变更的代价高得多。
"""

from __future__ import annotations

import asyncio
import os
import re
from logging.config import fileConfig
from typing import Any

from alembic import context
from bluebower_memory.models import Base
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# 命令行跑 `alembic upgrade head` 时进程环境里没有 DATABASE_URL —— 应用侧由
# pydantic-settings 的 env_file 读 .env，alembic 不经过那一层，所以这里自己读。
# CI 用真实环境变量，load_dotenv 不覆盖已存在的值，两边都不受影响。
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv 是 pydantic-settings 的传递依赖，理论上总在
    pass

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

DEFAULT_URL = "postgresql+asyncpg://bluebower:dev@localhost:5432/bluebower"


def _url() -> str:
    """优先级：-x url=... > DATABASE_URL > 本地默认。

    `-x url=...` 是为了在不改环境变量的前提下指向另一个库（比如对着预发跑一次
    `--sql` 离线出 SQL 给 DBA 审）。

    `sslmode=` → `ssl=` 是 `db.py::normalize_dsn_for_asyncpg` 的镜像操作：
    SQLAlchemy 的 asyncpg 方言只认 `ssl=`，拿到 `sslmode=` 会
    `TypeError: connect() got an unexpected keyword argument 'sslmode'`，
    而 Azure 门户给出的连接串恰恰是 `sslmode=`。
    """
    url = context.get_x_argument(as_dictionary=True).get("url") or os.getenv(
        "DATABASE_URL", DEFAULT_URL
    )
    return re.sub(r"([?&])sslmode=", r"\1ssl=", url)


_NOT_OWNED_BY_ALEMBIC = frozenset({"work_queue"})
"""不由 models.py 定义、因而不该被 autogenerate 管理的表。

`work_queue` 由 `queue.py::PostgresQueue.setup()` 用裸 DDL 创建 —— 它是本地
无 Service Bus 时的**退路实现细节**，刻意不进领域模型（生产走 Service Bus，
这张表根本不存在）。但 autogenerate 只看 `Base.metadata`，会把它判为
「库里有、模型里没有」⇒ 生成 `drop_table('work_queue')` **静默删掉队列**。
"""


def include_name(name: str | None, type_: str, parent_names: Any) -> bool:
    """签名由 alembic 规定，`parent_names` 用不到但不能省。"""
    del parent_names
    return not (type_ == "table" and name in _NOT_OWNED_BY_ALEMBIC)


def run_migrations_offline() -> None:
    """`--sql` 模式：不连库，把迁移打印成 SQL。"""
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    config.set_main_option("sqlalchemy.url", _url())
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())
