"""连接池与 Redis 客户端。design.md §8.1。"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urlsplit, urlunsplit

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


def app_role_dsn(admin_dsn: str, password: str) -> str:
    """把 owner 的连接串改写成受限角色的：只换用户名与口令，其余原样。

    **query 参数必须保留** —— Azure 的连接串带 `sslmode=require`，丢了它连不上，
    而报错（`server does not support SSL`）完全不指向"我把连接串重拼了一遍"。
    口令要 URL 转义：`token_urlsafe` 不会产生 `@` 或 `:`，但轮换时有人手填的口令会。
    """
    parts = urlsplit(normalize_dsn_for_asyncpg(admin_dsn))
    host = parts.hostname or "localhost"
    port = f":{parts.port}" if parts.port else ""
    netloc = f"{APP_ROLE}:{quote(password, safe='')}@{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


async def reset_scope(conn: Any) -> None:
    """把连接还原成 owner 身份。**`scope_to_user` 之后必须调用，放在 finally 里。**

    指望 asyncpg 归还连接时收拾是不够的，而且失败方式很隐蔽：它发的是
    `RESET ALL`，那条命令**不动 `role`** —— Postgres 给 `role` 和
    `session_authorization` 标了 `GUC_NO_RESET_ALL`，正是为了不让批量重置改变
    身份。实测（Azure Postgres 17）：归还再取出的连接上 `app.user_id` 已经没了，
    `current_user` 却仍是 `bluebower_app`。

    这个组合最难查：角色还在、归属没了，于是从池里拿到这条连接的**系统路径**
    （worker 查「谁有待办」、队列、telemetry 写 span）会安静地返回 0 行或撞
    permission denied —— 症状离原因隔着好几个请求。
    """
    await conn.execute("RESET ROLE")


async def create_pool(dsn: str, *, min_size: int = 2, max_size: int = 10) -> asyncpg.Pool:
    """asyncpg 直连池。`init` 在**每条新连接**上注册 JSON codec（池会复用连接，
    所以不能只在第一条上设）。"""
    return await asyncpg.create_pool(
        normalize_dsn_for_asyncpg(dsn),
        min_size=min_size,
        max_size=max_size,
        init=_register_json_codec,
    )


LOCK_CLASS_USER = 0x424C
"""advisory lock 的命名空间之一（'BL'）——「同一个用户同时只有一个 worker」。

两参数形式的第一个参数就是它。**换成单参数形式会和数据库里任何别的 advisory
lock 抢同一个键空间**，所以两个用途各占一个 class。
"""

LOCK_CLASS_RESEARCH = 0x424D
"""advisory lock 的命名空间之二（'BM'）——「同一套房源同时只有一次调研在跑」。

⚠️ **必须与 `LOCK_CLASS_USER` 不同。** 两者的第二个参数分别是
`hashtext(user_id)` 与 `hashtext(listing_id)`，落在同一个 class 里就会有
一个用户和一套房源哈希相同、于是互相阻塞的可能 —— 而那种阻塞看起来像是
「worker 卡住了」，没有任何线索指向哈希碰撞。

两个常量并排放在这里，就是为了让「它们不能相等」这件事有一个能看见的地方。
"""


APP_ROLE = "bluebower_app"
"""运行时角色（迁移 0015）。**RLS 不作用于表的 owner**，而应用连库用的就是建表的
那个账号 —— 不切到这个角色，策略一行都不生效。"""


async def scope_to_user(conn: Any, user_id: str) -> None:
    """把这条连接限制成「只看得见这个人的行」。

    一句话两件事，**一个来回**：切角色 + 设归属。写成两条 `SET` 也对，但 Repo
    的每个方法各取一次连接，两倍的往返在跨区连 Azure Postgres 时是能感觉到的。
    `SET ROLE` 不能带参数，`set_config('role', ...)` 可以 —— 于是 user_id 也就
    不必拼进 SQL 文本里。

    第三个参数 `false` = 会话级而非事务级：调用方不一定开事务。**用完必须
    `reset_scope`** —— 见那个函数里为什么不能指望连接池自己收拾。

    ⚠️ **忘记调用的后果是查不到，不是查到全部**：`current_setting('app.user_id',
    true)` 在没设时返回 NULL，策略里的 `user_id = NULL` 恒为 NULL。失败方向是
    安全的那侧 —— 这正是 RLS 相对应用层 `WHERE user_id` 的全部价值。
    """
    await conn.execute(
        "SELECT set_config('role', $1, false), set_config('app.user_id', $2, false)",
        APP_ROLE,
        user_id,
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
