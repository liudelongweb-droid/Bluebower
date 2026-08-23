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
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from .db import reset_scope, scope_to_user

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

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

    # 常驻 worker 的唤醒信号。`consume` 要求先知道用户是谁 —— 一轮 run 属于一个人 ——
    # 所以在能取工作之前，必须先能问「现在有谁有工作」。
    async def pending_users(self, *, limit: int = 32) -> list[str]: ...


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

DELIVERY_DELAY = timedelta(seconds=20)
"""入队之后多久才可被取走 —— **收藏的 debounce**。

收错了马上取消是常有的事（点岔了、看清楚发现不是想要的那条）。没有这段延迟，
那一下点击立刻变成一整条流水线：triage + research + valuation，实测约 $0.20，
而用户的意图在 5 秒后就撤销了。

⚠️ 它必须同时作用于 `consume` **与** `pending_users`：只挡取走不挡唤醒的话，
常驻 worker 会看见「这个人有工作」而每 2 秒空转一次，直到 20 秒过去。

这与 §5.1.1 偏好编辑的 10 分钟 debounce 是同一个道理，只是窗口短得多：
拖动滑块会在几分钟里产生十几次变更，而收藏是一次动作，20 秒够撤销、又不至于
让「收藏后约 70 秒出结果」变成 90 秒。取消收藏那条路会**直接删掉**待投递的行
（见 API 的 unsave 处理），所以撤销通常在 20 秒之内就生效了。
"""

_LOCK_TTL = timedelta(minutes=5)
"""认领后多久回到可取状态 —— Postgres 侧的「可见性超时」，对应 Service Bus 的锁过期。

没有它，进程在 `consume`（写 locked_at）与 `ack`（删行）之间死掉，那几行就永远锁着：
不会被任何人处理，又让常驻循环每个轮询周期都看见「这个用户有工作」而空转。5 分钟远
大于这两步之间的间隔（同一个 for 循环体内），所以不会造成重复处理。

必须是 timedelta 而不是 `'5 minutes'`：asyncpg 按 interval 的二进制格式编码参数，
喂字符串会在 bind 阶段直接报 `'str' object has no attribute 'days'`。
"""


class PostgresQueue:
    """`FOR UPDATE SKIP LOCKED` —— 本地开发不需要真队列。

    Service Bus 没有可靠的本地模拟器，所以 compose 里不起它。
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def _for_user(self, user_id: str) -> AsyncGenerator[Any]:
        """按人操作队列的连接：绑归属，用完还原。

        `work_queue` 上有 RLS 策略（迁移 0015），而 API 以受限角色连库 ——
        不绑归属的话入队会被 `WITH CHECK` 拒掉，取工作则一行都看不见。
        """
        async with self._pool.acquire() as conn:
            await scope_to_user(conn, user_id)
            try:
                yield conn
            finally:
                await reset_scope(conn)

    async def setup(self) -> None:
        """建表。**owner 才做得了** —— 受限角色在 public 上没有 CREATE 权限。

        由 worker 与 `scripts/bootstrap_local.py` 调用；API 不建表（它降权了）。
        """
        async with self._pool.acquire() as conn:
            await conn.execute(_DDL)

    async def enqueue(self, run_id: str, listing_id: str, *, user_id: str) -> None:
        async with self._for_user(user_id) as conn:
            await conn.execute(
                "INSERT INTO work_queue (run_id, listing_id, user_id) VALUES ($1,$2,$3) "
                "ON CONFLICT (run_id, listing_id) DO NOTHING",
                run_id,
                listing_id,
                user_id,
            )

    async def consume(self, *, max_items: int, user_id: str) -> AsyncIterator[WorkItem]:
        async with self._for_user(user_id) as conn:
            rows = await conn.fetch(
                """
                UPDATE work_queue SET locked_at = now()
                WHERE id IN (
                    SELECT id FROM work_queue
                    WHERE user_id = $2
                      AND (locked_at IS NULL OR locked_at < now() - $3::interval)
                      AND enqueued_at <= now() - $4::interval
                    ORDER BY enqueued_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT $1
                )
                RETURNING id, run_id, listing_id, user_id
                """,
                max_items,
                user_id,
                _LOCK_TTL,
                DELIVERY_DELAY,
            )
        for row in rows:
            yield WorkItem(
                row["run_id"], row["listing_id"], user_id=row["user_id"], receipt=row["id"]
            )

    async def ack(self, item: WorkItem) -> None:
        # `user_id` 为空只出现在测试的替身里 —— 真实路径上 consume 一定填了它。
        async with self._for_user(item.user_id) as conn:
            await conn.execute("DELETE FROM work_queue WHERE id = $1", item.receipt)

    async def pending_users(self, *, limit: int = 32) -> list[str]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user_id FROM work_queue
                WHERE (locked_at IS NULL OR locked_at < now() - $2::interval)
                  AND enqueued_at <= now() - $3::interval
                GROUP BY user_id
                ORDER BY min(enqueued_at)
                LIMIT $1
                """,
                limit,
                _LOCK_TTL,
                DELIVERY_DELAY,
            )
        # 按各自最早的入队时刻排 —— 多个用户同时有工作时，先来的先跑。
        return [r["user_id"] for r in rows]

    async def depth(self, *, user_id: str | None = None) -> int:
        if user_id is None:
            # 不带用户 = 全局深度，KEDA 按它伸缩。**系统路径**：跨用户是它的定义，
            # 所以这一支不绑归属，只能由 owner 身份的进程调。
            async with self._pool.acquire() as conn:
                return int(await conn.fetchval("SELECT count(*) FROM work_queue") or 0)
        async with self._for_user(user_id) as conn:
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
                    # 收藏的 debounce（见 DELIVERY_DELAY）。Service Bus 侧的等价物是
                    # **定时入队** —— 消息在到点之前对接收方不可见，也不计入队列深度，
                    # 于是 KEDA 不会为一条还在冷静期的消息把 worker 从 0 拉起来。
                    scheduled_enqueue_time_utc=datetime.now(UTC) + DELIVERY_DELAY,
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

    async def pending_users(self, *, limit: int = 32) -> list[str]:
        """**peek，不是 receive。** peek 不加锁、不改投递计数，消息仍留在队列里等
        `consume` 真正取走 —— 常驻循环只需要知道「该为谁跑一轮」，不需要现在就占住它们。
        """
        async with self._client.get_queue_receiver(self._queue_name) as receiver:
            messages = await receiver.peek_messages(max_message_count=limit)
        users: list[str] = []
        for msg in messages:
            user_id = json.loads(str(msg)).get("user_id")
            if user_id and user_id not in users:
                users.append(user_id)
        return users

    async def depth(self, *, user_id: str | None = None) -> int:
        # Service Bus 的深度由 KEDA 直接查管理 API —— 应用侧不需要
        raise NotImplementedError("KEDA queries Service Bus metrics directly")


def build_queue(pool: asyncpg.Pool, connection_string: str | None, queue_name: str) -> Queue:
    """连接串为空 ⇒ 本地 Postgres 实现。一个开关切换两种环境。"""
    if connection_string:
        return ServiceBusQueue(connection_string, queue_name)
    return PostgresQueue(pool)
