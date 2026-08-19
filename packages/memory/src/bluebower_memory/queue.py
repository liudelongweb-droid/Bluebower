"""队列抽象 —— 本地 Postgres，生产 Service Bus。

**只有增量 lane 入队。** 存量重评由 §5.1.4 的失效查询驱动、不入队 ——
省掉第二个队列组件，且 KEDA 仍只按增量队列深度伸缩（存量重评在 worker
已经起来之后顺带做，不需要它触发扩容）。

**队列重投与 checkpoint 恢复天然对齐**（§3.1.4）：消息未 ack 被重投，
消费者用同一个 `thread_id = f"{run_id}:{listing_id}"` invoke，
LangGraph 从中断处续跑 —— 幂等性不需要额外设计。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import asyncpg


@dataclass(frozen=True, slots=True)
class WorkItem:
    run_id: str
    listing_id: str
    user_id: str = ""
    """这条工作属于谁。Service Bus 那侧从消息体里读。"""
    receipt: object | None = None
    """底层实现的 ack 凭据。Postgres 是行 id，Service Bus 是 message 对象。"""


class Queue(Protocol):
    async def enqueue(self, run_id: str, listing_id: str, *, user_id: str) -> None: ...

    # ⚠️ 刻意**不是** `async def`。实现是 async generator（函数体里有 yield），
    # 调用它同步返回一个 AsyncIterator，不返回 coroutine。
    # 写成 `async def` 会让协议声明成 `Coroutine[..., AsyncIterator]`，
    # 于是 `async for item in queue.consume(...)` 在类型上不成立
    # （pyright 报 reportGeneralTypeIssues：__aiter__ 未定义）。
    # `user_id` 不是可选的：一轮 run 属于一个人，用他的偏好评分。取到别人的
    # 工作项不会报错 —— 只会拿 A 的偏好去评 B 收藏的房子。
    def consume(self, *, max_items: int, user_id: str) -> AsyncIterator[WorkItem]: ...

    async def ack(self, item: WorkItem) -> None: ...
    async def depth(self, *, user_id: str | None = None) -> int: ...


# ════════════════════════════════════════════════════════ 本地：Postgres
_DDL = """
CREATE TABLE IF NOT EXISTS work_queue (
    id          bigserial PRIMARY KEY,
    run_id      text NOT NULL,
    listing_id  text NOT NULL,
    user_id     text NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
    enqueued_at timestamptz NOT NULL DEFAULT now(),
    locked_at   timestamptz,
    UNIQUE (run_id, listing_id)
);
"""


class PostgresQueue:
    """`FOR UPDATE SKIP LOCKED` —— 本地开发不需要真队列。

    Service Bus 没有可靠的本地模拟器，所以 compose 里不起它。
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def setup(self) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(_DDL)

    async def enqueue(self, run_id: str, listing_id: str, *, user_id: str) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO work_queue (run_id, listing_id, user_id) VALUES ($1,$2,$3) "
                "ON CONFLICT (run_id, listing_id) DO NOTHING",
                run_id,
                listing_id,
                user_id,
            )

    async def consume(self, *, max_items: int, user_id: str) -> AsyncIterator[WorkItem]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                UPDATE work_queue SET locked_at = now()
                WHERE id IN (
                    SELECT id FROM work_queue
                    WHERE locked_at IS NULL AND user_id = $2
                    ORDER BY enqueued_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT $1
                )
                RETURNING id, run_id, listing_id, user_id
                """,
                max_items,
                user_id,
            )
        for row in rows:
            yield WorkItem(
                row["run_id"], row["listing_id"], user_id=row["user_id"], receipt=row["id"]
            )

    async def ack(self, item: WorkItem) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("DELETE FROM work_queue WHERE id = $1", item.receipt)

    async def depth(self, *, user_id: str | None = None) -> int:
        async with self._pool.acquire() as conn:
            if user_id is None:
                # 不带用户 = 全局深度，KEDA 按它伸缩。
                return int(await conn.fetchval("SELECT count(*) FROM work_queue") or 0)
            return int(
                await conn.fetchval("SELECT count(*) FROM work_queue WHERE user_id = $1", user_id)
                or 0
            )


# ════════════════════════════════════════════════════════ 生产：Service Bus
class ServiceBusQueue:
    """KEDA 按此队列深度伸缩 worker（空闲缩到 0）。

    不 ack ⇒ Service Bus 重投 ⇒ 同 thread_id 续跑。见模块 docstring。
    """

    def __init__(self, connection_string: str, queue_name: str) -> None:
        from azure.servicebus.aio import ServiceBusClient

        self._client = ServiceBusClient.from_connection_string(connection_string)
        self._queue_name = queue_name

    async def enqueue(self, run_id: str, listing_id: str, *, user_id: str) -> None:
        from azure.servicebus import ServiceBusMessage

        async with self._client.get_queue_sender(self._queue_name) as sender:
            await sender.send_messages(
                ServiceBusMessage(
                    json.dumps({"run_id": run_id, "listing_id": listing_id, "user_id": user_id}),
                    # 去重：同一候选在同一轮只处理一次
                    message_id=f"{run_id}:{listing_id}",
                )
            )

    async def consume(self, *, max_items: int, user_id: str) -> AsyncIterator[WorkItem]:
        async with self._client.get_queue_receiver(self._queue_name) as receiver:
            for msg in await receiver.receive_messages(max_message_count=max_items):
                body = json.loads(str(msg))
                # ⚠️ Service Bus 没有「只取这个用户的消息」这种取法（除非用 session
                # 或 subscription filter）。先取出来再筛：别人的就跳过且**不 ack**，
                # 让它回到队列，由那个用户的那一轮取走。
                if body.get("user_id") != user_id:
                    continue
                yield WorkItem(
                    body["run_id"],
                    body["listing_id"],
                    user_id=body["user_id"],
                    receipt=(receiver, msg),
                )

    async def ack(self, item: WorkItem) -> None:
        receiver, msg = item.receipt  # type: ignore[misc]
        await receiver.complete_message(msg)

    async def depth(self, *, user_id: str | None = None) -> int:
        # Service Bus 的深度由 KEDA 直接查管理 API —— 应用侧不需要
        raise NotImplementedError("KEDA queries Service Bus metrics directly")


def build_queue(pool: asyncpg.Pool, connection_string: str | None, queue_name: str) -> Queue:
    """连接串为空 ⇒ 本地 Postgres 实现。一个开关切换两种环境。"""
    if connection_string:
        return ServiceBusQueue(connection_string, queue_name)
    return PostgresQueue(pool)
