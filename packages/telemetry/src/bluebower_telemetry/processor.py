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
from typing import TYPE_CHECKING, Any

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

from .attributes import PAYLOAD_INPUT, PAYLOAD_KEYS, PAYLOAD_OUTPUT

if TYPE_CHECKING:
    import asyncpg
    from redis.asyncio import Redis

log = logging.getLogger(__name__)

_INSERT = """
INSERT INTO trace_span (
    span_id, parent_span_id, trace_id, run_id, listing_id,
    name, started_at, ended_at, latency_ms, status, error,
    attributes, payload_input, payload_output
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
ON CONFLICT (span_id) DO NOTHING
"""


def _hex(value: int | None, width: int) -> str | None:
    return format(value, f"0{width}x") if value else None


class PostgresRedisSpanProcessor(SpanProcessor):
    """on_end 是同步的，而写库是异步的 —— 用队列桥接。

    队列**必须可 flush**：外层循环在读 `run_cost` 判断预算熔断之前要调 `flush()`，
    否则读到的是尚未落库的陈旧花费（§3.1.4 第 ❹ 步）。
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        redis: Redis,
        *,
        channel: str = "bluebower:progress",
        queue_size: int = 2048,
    ) -> None:
        self._pool = pool
        self._redis = redis
        self._channel = channel
        self._queue: asyncio.Queue[ReadableSpan] = asyncio.Queue(maxsize=queue_size)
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
        try:
            self._queue.put_nowait(span)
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
            span = await self._queue.get()
            try:
                await self._write(span)
            except Exception:
                log.exception("failed to persist span name=%s", span.name)
            finally:
                self._queue.task_done()

    async def _write(self, span: ReadableSpan) -> None:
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
            attrs.get("bluebower.run_id"),
            attrs.get("bluebower.listing_id"),
            span.name,
            span.start_time,
            span.end_time,
            latency_ms,
            span.status.status_code.name,
            span.status.description,
            json.dumps(attrs, default=str),
            payload_in if isinstance(payload_in, str) else json.dumps(payload_in, default=str),
            payload_out if isinstance(payload_out, str) else json.dumps(payload_out, default=str),
        )

        async with self._pool.acquire() as conn:
            await conn.execute(_INSERT, *row)

        # publish 只给「运行进度流」用（§9 的一行状态流），不是完整轨迹树 ——
        # 轨迹树由 Langfuse 承担（§6.4 双 sink）。所以这里只发轻量摘要。
        await self._redis.publish(
            self._channel,
            json.dumps(
                {
                    "run_id": attrs.get("bluebower.run_id"),
                    "listing_id": attrs.get("bluebower.listing_id"),
                    "span": span.name,
                    "status": span.status.status_code.name,
                    "latency_ms": latency_ms,
                    "cost_usd": attrs.get("bluebower.cost.usd"),
                },
                default=str,
            ),
        )
