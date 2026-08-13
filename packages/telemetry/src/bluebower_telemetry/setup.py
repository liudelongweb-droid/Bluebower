"""OTel 初始化。design.md §6.3。

只用 tracing 那一部分。**不用 Collector**（无中间层需求，SpanProcessor 直接落库）、
不用 metrics / logs 柱子、不引入任何新的运行组件。

选 OTel 而非手写 span 类的首要理由是**上下文传播**：异步链路里正确维护
parent-child 关系（`asyncio.create_task` 拿到的是 context 拷贝；Claude 一次响应
可返回多个 tool_use 块并发执行，需各自认领同一个父 span）。手写 contextvars
约 60–80 行且容易出静默 bug —— 错了的表现是轨迹树结构错乱，可能几周不被发现。
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from .processor import PostgresRedisSpanProcessor

if TYPE_CHECKING:
    import asyncpg
    from redis.asyncio import Redis

log = logging.getLogger(__name__)

_TRACER_NAME = "bluebower"


async def init_tracing(
    pool: asyncpg.Pool,
    redis: Redis | None,
    *,
    service_name: str = "bluebower",
    otlp_endpoint: str | None = None,
) -> PostgresRedisSpanProcessor:
    """返回主 processor —— 调用方需要它的 `flush()`（预算熔断前必调）。

    `redis=None`（开发期无 Redis）只关掉进度流 publish，span 仍然写 Postgres ——
    成本核算与预算熔断读的是 Postgres，不受影响。

    `otlp_endpoint` 非空时注册第二个 sink（开发期 Phoenix / 生产 Langfuse）。
    双 sink 是同一份 span 数据两个出口，不需要 ETL。
    """
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": service_name,
                "service.version": os.getenv("APP_VERSION", "dev"),
            }
        )
    )

    primary = PostgresRedisSpanProcessor(pool, redis)
    provider.add_span_processor(primary)

    if otlp_endpoint:
        # 第二 sink 是可选的锦上添花：即使完全不用，方案也是完整的。
        try:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                OTLPSpanExporter,
            )
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint))
            )
            log.info("secondary trace sink enabled: %s", otlp_endpoint)
        except ImportError:
            log.warning("otlp endpoint set but exporter not installed; skipping second sink")

    trace.set_tracer_provider(provider)
    return primary


def tracer() -> trace.Tracer:
    return trace.get_tracer(_TRACER_NAME)
