"""连接池与 Redis 客户端。design.md §8.1。"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Protocol

import asyncpg
from redis.asyncio import Redis

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class SqlConn(Protocol):
    """跑查询所需的最小接口。

    `pool.acquire()` 给的是 `PoolConnectionProxy` 而不是 `Connection`，两者都满足
    这个协议。用协议而不是具体类，让 `staleness.py` 之类的调用方不依赖 asyncpg
    的内部类型层次 —— 也让测试可以塞一个假连接。
    """

    # `**kwargs` 是必需的：asyncpg 的真实签名带 `timeout` / `record_class` 等
    # 关键字参数，协议若不留出它们，`PoolConnectionProxy` 就不满足本协议。
    async def fetch(self, query: str, *args: Any, **kwargs: Any) -> list[Any]: ...
    async def fetchrow(self, query: str, *args: Any, **kwargs: Any) -> Any: ...
    async def fetchval(self, query: str, *args: Any, **kwargs: Any) -> Any: ...
    async def execute(self, query: str, *args: Any, **kwargs: Any) -> Any: ...


DB_PUBSUB = 0
"""SSE 运行进度流。"""
DB_CHECKPOINT = 1
"""LangGraph checkpoint（TTL 48h）。独立 db index 便于重置开发环境时
安全 FLUSHDB 而不炸掉 SSE 通道 —— 内存是共享的，所以不隔离容量。"""


def normalize_dsn_for_asyncpg(dsn: str) -> str:
    """剥掉 SQLAlchemy 的驱动前缀，并把 `ssl=` 归一化成 `sslmode=`。

    **两个生态对 TLS 参数的叫法不同，而同一个 `DATABASE_URL` 被两边共用**：

      asyncpg      认 `sslmode=require`；给 `ssl=require` 会把它当作**服务器运行时
                   参数**去 SET，报 `CantChangeRuntimeParamError: parameter "ssl"
                   cannot be changed now`
      SQLAlchemy   认 `ssl=require`；给 `sslmode=require` 直接
                   `TypeError: connect() got an unexpected keyword argument 'sslmode'`

    Azure 门户复制出来的连接串用的是 `sslmode=` —— 照抄进 .env 的话应用能跑但
    `alembic upgrade head` 当场挂。所以两侧各归一化一次，让两种写法都不出错。
    """
    dsn = dsn.replace("postgresql+asyncpg://", "postgresql://")
    return re.sub(r"([?&])ssl=", r"\1sslmode=", dsn)


def _dump_json(value: object) -> str:
    """`set_type_codec` 的 encoder。写成具名函数而不是 lambda 纯粹为了类型 ——
    asyncpg 没给这个回调标注，inline lambda 的参数在 strict 下是 unknown。"""
    return json.dumps(value, default=str)


async def _register_json_codec(conn: Any) -> None:
    """让 JSONB 列在 Python 侧是 dict/list，而不是 str。

    **asyncpg 默认把 json/jsonb 原样当文本收发** —— 不注册 codec 的话
    `repo.current_preference()` 里的 `{**row["payload"]}` 会抛
    `TypeError: 'str' object is not a mapping`，而 §9 的看板路由
    `list(r["red_flags"] or [])` 会静默地按字符逐个拆开。

    编码器带 `default=str`：span 的 attributes 里可能有 datetime 之类
    不可直接序列化的值，宁可降级成字符串也不要让整条 trace 写入失败。
    """
    for typename in ("json", "jsonb"):
        await conn.set_type_codec(
            typename,
            encoder=_dump_json,
            decoder=json.loads,
            schema="pg_catalog",
        )


async def create_pool(dsn: str, *, min_size: int = 2, max_size: int = 10) -> asyncpg.Pool:
    """asyncpg 直连池。`init` 在**每条新连接**上注册 JSON codec（池会复用连接，
    所以不能只在第一条上设）。"""
    return await asyncpg.create_pool(
        normalize_dsn_for_asyncpg(dsn),
        min_size=min_size,
        max_size=max_size,
        init=_register_json_codec,
    )


def create_redis(url: str, *, db: int = DB_PUBSUB) -> Redis:
    return Redis.from_url(url, db=db, decode_responses=True)


async def progress_subscriber(redis: Redis, channel: str) -> AsyncIterator[str]:
    """SSE 端点用。多副本天然可行 —— pub/sub 广播给所有订阅者。

    ⚠️ ingress-nginx 必须关 `proxy_buffering`，否则 SSE 会被缓冲住。
    """
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)
    try:
        async for message in pubsub.listen():
            if message["type"] == "message":
                yield str(message["data"])
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
