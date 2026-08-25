"""Agent observability。design.md §6。

trace 在本系统里扮演**三个角色**，第三个是关键：

  1. 可观测性  —— 调试、演示（trace explorer 由 Langfuse 承担，§6.4）
  2. 评估基底  —— trajectory evaluation（§7）、Quality Agent 的根因诊断
  3. **计量**   —— usage metering / cost attribution。§3.1.4 的预算熔断在
                  **控制路径上**读它 ⇒ 对写入可靠性与及时性的要求高一个档次，
                  且不能是远端读取。

第三个角色决定了主存储必须是与领域表同库的 Postgres（§6.1）。
"""

from . import attributes
from .ambient import bind_user
from .anthropic_client import (
    MAX_PARSE_ATTEMPTS,
    InstrumentedAnthropic,
    OutputRejectedError,
    StructuredOutputError,
)
from .caching import CACHE_TTL_1H, build_valuation_system
from .cost import (
    MIN_CALLS_FOR_REVIEW,
    NodeCost,
    aggregate_spans,
    drop_unknown_nodes,
    review_cost,
    waste_signals,
)
from .pricing import ROUTES, ModelRoute, UnitPrice, compute_cost_usd, unit_price
from .processor import PostgresRedisSpanProcessor, ResetConnection, ScopeConnection
from .setup import init_tracing, traced, tracer
from .spans import candidate_span, node_span, tool_span

__all__ = [
    "CACHE_TTL_1H",
    "MAX_PARSE_ATTEMPTS",
    "MIN_CALLS_FOR_REVIEW",
    "ROUTES",
    "InstrumentedAnthropic",
    "ModelRoute",
    "NodeCost",
    "OutputRejectedError",
    "PostgresRedisSpanProcessor",
    "ResetConnection",
    "ScopeConnection",
    "StructuredOutputError",
    "UnitPrice",
    "aggregate_spans",
    "attributes",
    "bind_user",
    "build_valuation_system",
    "candidate_span",
    "compute_cost_usd",
    "drop_unknown_nodes",
    "init_tracing",
    "node_span",
    "review_cost",
    "tool_span",
    "traced",
    "tracer",
    "unit_price",
    "waste_signals",
]
