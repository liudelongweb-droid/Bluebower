"""连接池与 Redis 客户端。design.md §8.1。"""

from __future__ import annotations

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


async def create_pool(dsn: str, *, min_size: int = 2, max_size: int = 10) -> asyncpg.Pool:
    """asyncpg 直连池。DSN 里的 `+asyncpg` 驱动前缀要剥掉（那是 SQLAlchemy 的写法）。"""
    return await asyncpg.create_pool(
        dsn.replace("postgresql+asyncpg://", "postgresql://"),
        min_size=min_size,
        max_size=max_size,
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
