"""自定义 SpanProcessor —— 主 sink 写 Postgres，同时 publish 到 Redis。design.md §6.4 / §6.5。

**为什么主存储必须是与领域表同库的 Postgres**（§6.1）：trace 同时承担
usage metering，而 §3.1.4 的预算熔断在**控制路径上**读它；且 §7/§9 的多项
查询要把 span 与领域表 join（`SCORED_DEGRADED` 候选的平均成本、
precision@10 与每轮成本的相关性）。厂商工具的库做不到这两件事。

**事务边界**（§6.5）：span 边产生边提交，**不进 persist_node 的领域事务**。
代价是崩溃时可能出现「有 span 无终态」的孤儿轨迹 —— 但那条中断的轨迹
恰好是抢占发生的证据，而终态机本来就把该候选归为未处理、下轮重试。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

from .ambient import ambient_ids, ambient_user
from .attributes import PAYLOAD_INPUT, PAYLOAD_KEYS, PAYLOAD_OUTPUT

if TYPE_CHECKING:
    import asyncpg
    from redis.asyncio import Redis

log = logging.getLogger(__name__)

_INSERT = """
INSERT INTO trace_span (
    span_id, parent_span_id, trace_id, run_id, listing_id,
    name, started_at, ended_at, latency_ms, status, error,
    attributes, payload_input, payload_output, user_id
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
ON CONFLICT (span_id) DO NOTHING
"""


def _hex(value: int | None, width: int) -> str | None:
    return format(value, f"0{width}x") if value else None


def _ts(nanos: int | None) -> datetime | None:
    """OTel 的 `span.start_time` / `end_time` 是**自 epoch 的纳秒整数**，不是 datetime。

    列是 timestamptz，直接塞整数会让**每一条 span 都写不进去**：
    `DataError: expected a datetime.date or datetime.datetime instance, got 'int'`。
    而 span 同时承担 usage metering —— 全部写失败意味着 `run_cost` 恒为 0，
    §3.6 的预算熔断永远不触发，静默烧钱。
    """
    return datetime.fromtimestamp(nanos / 1_000_000_000, tz=UTC) if nanos else None


def _as_json(value: Any) -> Any:
    """JSONB 列现在由连接上的 JSON codec 序列化（见 db.py），所以这里要交**对象**。

    payload 是 `anthropic_client._truncate()` 产出的 JSON **文本**，且超过 100k 时
    会被截断 —— 截断后的字符串不再是合法 JSON，直接入库会被 Postgres 拒绝。
    所以解析失败时包进 `{"raw": ...}`：宁可留一份不可解析但可读的记录，
    也不要整条 span 写不进去（span 同时承担 usage metering，丢了成本就统计不全）。
    """
    if value is None or isinstance(value, dict | list):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {"raw": value}
    return {"raw": str(value)}


class PostgresRedisSpanProcessor(SpanProcessor):
    """on_end 是同步的，而写库是异步的 —— 用队列桥接。

    队列**必须可 flush**：外层循环在读 `run_cost` 判断预算熔断之前要调 `flush()`，
    否则读到的是尚未落库的陈旧花费（§3.1.4 第 ❹ 步）。
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        redis: Redis | None,
        *,
        channel: str = "bluebower:progress",
        queue_size: int = 2048,
    ) -> None:
        """`redis=None` = 开发期无 Redis：只写 Postgres，跳过进度流 publish。

        不这么做的话每条 span 都会刷一个 `ConnectionRefusedError` 堆栈 ——
        而 span 写入本身是成功的（publish 在 INSERT 之后），于是噪音会淹没真实错误。
        """
        self._pool = pool
        self._redis = redis
        self._channel = channel
        self._queue: asyncio.Queue[
            tuple[ReadableSpan, tuple[str | None, str | None], str | None]
        ] = asyncio.Queue(maxsize=queue_size)
        self._loop = asyncio.get_running_loop()
        self._drain_task = self._loop.create_task(self._drain(), name="span-drain")
        self._stopped = False

    # ------------------------------------------------------------ SpanProcessor
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """不做任何事 —— 只在 on_end 落库。

        span 尚未结束时没有 latency/usage 可写，而「运行进度流」的实时性
        由节点粒度保证（每个节点结束即 publish），不需要 start 事件。
        """

    def on_end(self, span: ReadableSpan) -> None:
        if self._stopped:
            return
        # ⚠️ ambient id **必须在这里读**，不能留到 `_write`。`on_end` 与 span 结束在
        # 同一个 context（contextvar 还是对的）；`_write` 跑在 drain 任务里，那是
        # 另一个 context，读到的会是默认值 (None, None)。
        try:
            # 用户同理必须在这里读 —— 它和 ambient_ids 是同一个 context。
            self._queue.put_nowait((span, ambient_ids(), ambient_user()))
        except asyncio.QueueFull:
            # 宁可丢一条 span 也不阻塞 agent 主循环。丢弃要记账 —— 静默丢失
            # 会让 Cost Agent 的成本统计偏低而无人知晓。
            log.warning("span queue full, dropped span name=%s", span.name)

    def shutdown(self) -> None:
        self._stopped = True
        self._drain_task.cancel()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        """OTel 的同步接口。异步调用方请用 `await flush()`。"""
        fut = asyncio.run_coroutine_threadsafe(self.flush(), self._loop)
        try:
            fut.result(timeout=timeout_millis / 1000)
        except Exception:
            log.exception("force_flush failed")
            return False
        return True

    async def flush(self) -> None:
        """等队列排空。预算熔断读 run_cost 之前必须调用。"""
        await self._queue.join()

    # ------------------------------------------------------------ 内部
    async def _drain(self) -> None:
        while True:
            span, ids, user_id = await self._queue.get()
            try:
                await self._write(span, ids, user_id)
            except Exception:
                log.exception("failed to persist span name=%s", span.name)
            finally:
                self._queue.task_done()

    async def _write(
        self, span: ReadableSpan, ids: tuple[str | None, str | None], user_id: str | None
    ) -> None:
        raw: dict[str, Any] = dict(span.attributes or {})

        # 大 payload 挑出来写专门的 JSONB 列 —— OTel attribute 只能放标量。
        payload_in = raw.pop(PAYLOAD_INPUT, None)
        payload_out = raw.pop(PAYLOAD_OUTPUT, None)
        attrs = {k: v for k, v in raw.items() if k not in PAYLOAD_KEYS}

        # pyright 抓到的真 bug：`get_span_context()` 返回 `SpanContext | None`。
        # 无 context 的 span 没有 span_id 可作主键 —— 只能丢，但要记账。
        ctx = span.get_span_context()
        if ctx is None:
            log.warning("span without context, dropped name=%s", span.name)
            return

        parent = span.parent
        latency_ms = (
            (span.end_time - span.start_time) / 1_000_000
            if span.end_time and span.start_time
            else None
        )

        row = (
            _hex(ctx.span_id, 16),
            _hex(parent.span_id if parent else None, 16),
            _hex(ctx.trace_id, 32),
            # span 自己的 attribute 优先；`llm.*` span 没有，用 ambient 兜底
            attrs.get("bluebower.run_id") or ids[0],
            attrs.get("bluebower.listing_id") or ids[1],
            span.name,
            _ts(span.start_time),
            _ts(span.end_time),
            latency_ms,
            span.status.status_code.name,
            span.status.description,
            attrs,
            _as_json(payload_in),
            _as_json(payload_out),
            # 花费的归属。**可空** —— eval 与维护任务不属于任何用户，
            # 而按用户的日额度只该统计用户自己触发的那些。
            attrs.get("bluebower.user_id") or user_id,
        )

        async with self._pool.acquire() as conn:
            await conn.execute(_INSERT, *row)

        # publish 只给「运行进度流」用（§9 的一行状态流），不是完整轨迹树 ——
        # 轨迹树由 Langfuse 承担（§6.4 双 sink）。所以这里只发轻量摘要。
        if self._redis is None:
            return
        # 频道按用户分。不分的话 A 的进度会广播给正在看 SSE 的 B ——
        # 不会报错，只是别人的房源在你的界面上滚过去。
        owner = attrs.get("bluebower.user_id") or user_id
        await self._redis.publish(
            f"{self._channel}:{owner}" if owner else self._channel,
            json.dumps(
                {
                    # 与 INSERT 用同一套兜底，否则进度流里的 llm 事件也没有归属
                    "run_id": attrs.get("bluebower.run_id") or ids[0],
                    "listing_id": attrs.get("bluebower.listing_id") or ids[1],
                    "span": span.name,
                    "status": span.status.status_code.name,
                    "latency_ms": latency_ms,
                    "cost_usd": attrs.get("bluebower.cost.usd"),
                },
                default=str,
            ),
        )
