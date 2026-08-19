"""触发运行 + SSE 运行进度流。design.md §8.2 / §9。

**统一执行路径**：定时触发（CronJob）和前端「立即运行」按钮都只往同一个队列
发消息，worker 是唯一执行入口。这个端点不自己跑 agent。

**进度流不是完整轨迹树** —— 轨迹树由 Langfuse 承担（§6.4）。这里只推一行状态
（`12/47 · research(listing_42)`），成本极低但演示了实时性。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from asyncpg.exceptions import UndefinedTableError
from bluebower_contracts import SERIALIZED_DEFAULTS_REQUIRED
from bluebower_memory import progress_subscriber
from fastapi import APIRouter
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from ..auth import CurrentUser
from ..deps import PoolDep, QueueDep, RedisDep, SettingsDep, as_user

router = APIRouter(prefix="/runs", tags=["runs"])


class TriggerRequest(BaseModel):
    listing_ids: list[str] | None = None
    """留空 = 让 worker 按 §5.1.4 的失效查询自行决定处理谁。"""


class TriggerResponse(BaseModel):
    run_id: str
    enqueued: int


@router.post("/trigger", response_model=TriggerResponse)
async def trigger(
    body: TriggerRequest, user: CurrentUser, queue: QueueDep, pool: PoolDep
) -> TriggerResponse:
    """手动触发一轮。**只动这个人自己的房源。**"""
    from datetime import UTC, datetime
    from uuid import uuid4

    run_id = f"run_{datetime.now(UTC):%Y%m%dT%H%M%S}_{uuid4().hex[:6]}"

    listing_ids = body.listing_ids
    if listing_ids is None:
        # 只入队增量 lane。存量重评由 worker 的 SQL 查询驱动，不入队。
        #
        # 候选从**这个人当前收藏着的**房源里取，不是表里所有还在售的 —— 后者在
        # 扩展采集下等于"他浏览过的一切"，会把一堆只扫过一眼的房子塞进队列。
        async with as_user(pool, user.id) as conn:
            rows = await conn.fetch(
                """
                SELECT l.id FROM listing l
                JOIN favorite f ON f.listing_id = l.id
                                AND f.user_id = $1 AND f.status = 'active'
                LEFT JOIN listing_valuation v ON v.listing_id = l.id AND v.user_id = $1
                WHERE l.status = 'still_listed' AND v.listing_id IS NULL
                LIMIT 200
                """,
                user.id,
            )
        listing_ids = [r["id"] for r in rows]

    for listing_id in listing_ids:
        await queue.enqueue(run_id, listing_id, user_id=user.id)
    return TriggerResponse(run_id=run_id, enqueued=len(listing_ids))


@router.get("/progress")
async def progress(
    user: CurrentUser, redis: RedisDep, settings: SettingsDep
) -> EventSourceResponse:
    """SSE。多副本天然可行 —— Redis pub/sub 广播给所有订阅者。

    ⚠️ ingress-nginx 必须关 `proxy_buffering`，否则事件会被缓冲住
    （见 infra/k8s/ingress.yaml 的 annotation）。
    """

    async def event_stream() -> AsyncIterator[dict[str, str]]:
        if redis is None:
            # 开发期无 Redis：发一条说明后正常收流，而不是 500 或空转。
            # 前端的 `subscribeProgress` 只监听 `span` 事件，所以这条用 `notice`
            # 事件类型 —— 它会被静默忽略，页面停在「等待事件…」而不是报错。
            yield {
                "event": "notice",
                "data": '{"detail":"REDIS_URL unset — progress stream disabled"}',
            }
            return
        async for payload in progress_subscriber(redis, f"{settings.progress_channel}:{user.id}"):
            yield {"event": "span", "data": payload}

    return EventSourceResponse(event_stream(), ping=15)


class RunSummary(BaseModel):
    run_id: str
    started_at: str
    cost_usd: float
    scored: int
    degraded: int
    deferred_budget: int
    langfuse_hint: str
    """深链提示 —— 完整轨迹在 Langfuse 里按 trace_id 查（§6.4）。"""


@router.get("", response_model=list[RunSummary])
async def list_runs(user: CurrentUser, pool: PoolDep, limit: int = 20) -> list[RunSummary]:
    """**只列这个人的轮次。**

    span 的 `user_id` 可空（系统级任务不属于任何人），所以这里是 `= $2` 而不是
    `IS NOT DISTINCT FROM` —— 系统轮次不该出现在用户的列表里。
    """
    async with as_user(pool, user.id) as conn:
        rows = await conn.fetch(
            """
            SELECT s.run_id,
                   min(s.started_at) AS started_at,
                   COALESCE(sum((s.attributes->>'bluebower.cost.usd')::float8), 0) AS cost,
                   count(*) FILTER (
                     WHERE s.attributes->>'bluebower.terminal_state' = 'SCORED') AS scored,
                   count(*) FILTER (
                     WHERE s.attributes->>'bluebower.terminal_state' = 'SCORED_DEGRADED')
                     AS degraded,
                   count(*) FILTER (
                     WHERE s.attributes->>'bluebower.terminal_state' = 'DEFERRED_BUDGET')
                     AS deferred
            FROM trace_span s
            WHERE s.run_id IS NOT NULL AND s.user_id = $2
            GROUP BY s.run_id
            ORDER BY min(s.started_at) DESC
            LIMIT $1
            """,
            limit,
            user.id,
        )
    return [
        RunSummary(
            run_id=r["run_id"],
            started_at=r["started_at"].isoformat(),
            cost_usd=float(r["cost"]),
            scored=int(r["scored"]),
            degraded=int(r["degraded"]),
            deferred_budget=int(r["deferred"]),
            langfuse_hint=f"search trace by run_id={r['run_id']}",
        )
        for r in rows
    ]


@router.get("/{run_id}/spans")
async def run_spans(run_id: str, user: CurrentUser, pool: PoolDep) -> list[dict[str, object]]:
    """span 明细。给评估看板与调试用，不做完整树渲染（那是 Langfuse 的活）。"""
    async with as_user(pool, user.id) as conn:
        rows = await conn.fetch(
            """
            SELECT span_id, parent_span_id, name, listing_id, latency_ms, status,
                   attributes
            FROM trace_span WHERE run_id = $1 AND user_id = $2 ORDER BY started_at
            """,
            run_id,
            user.id,
        )
    return [
        {
            "span_id": r["span_id"],
            "parent_span_id": r["parent_span_id"],
            "name": r["name"],
            "listing_id": r["listing_id"],
            "latency_ms": r["latency_ms"],
            "status": r["status"],
            "attributes": json.loads(r["attributes"])
            if isinstance(r["attributes"], str)
            else r["attributes"],
        }
        for r in rows
    ]


class QueueDepth(BaseModel):
    """队列里还有多少条没人取。

    ⚠️ **这个数字此前在界面上完全看不见。** 点了 Re-score / Run now 之后，消息躺在
    `work_queue` 里等 worker，而看板上没有任何东西提示「排了一条」—— 表现就是
    「点了没反应」。深度是队列唯一需要暴露的状态，KEDA 也正是按它伸缩（§8.2）。
    """

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    depth: int
    oldest_enqueued_at: str | None = None
    """最早那条排了多久 —— 一直不变就说明没有 worker 在消费，而不是队列是空的。"""


@router.get("/queue", response_model=QueueDepth)
async def queue_depth(user: CurrentUser, pool: PoolDep) -> QueueDepth:
    """本地 Postgres 队列的深度。

    ⚠️ 只对 Postgres 实现有意义。生产用 Service Bus 时这张表不存在，
    此时返回 0 而不是 500 —— 队列深度是**展示信息**，取不到不该让整页挂掉。
    """
    try:
        async with as_user(pool, user.id) as conn:
            row = await conn.fetchrow(
                """
                SELECT count(*) AS depth, min(enqueued_at) AS oldest
                FROM work_queue WHERE locked_at IS NULL AND user_id = $1
                """,
                user.id,
            )
    except UndefinedTableError:
        # 生产走 Service Bus，这张表根本不存在 —— 那不是错误，是另一种部署
        return QueueDepth(depth=0)
    if row is None:
        return QueueDepth(depth=0)
    return QueueDepth(
        depth=int(row["depth"]),
        oldest_enqueued_at=row["oldest"].isoformat() if row["oldest"] else None,
    )
