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
from .anthropic_client import (
    MAX_PARSE_ATTEMPTS,
    InstrumentedAnthropic,
    OutputRejectedError,
    StructuredOutputError,
)
from .caching import CACHE_TTL_1H, build_valuation_system
from .pricing import ROUTES, ModelRoute, UnitPrice, compute_cost_usd, unit_price
from .processor import PostgresRedisSpanProcessor
from .setup import init_tracing, tracer
from .spans import candidate_span, node_span, tool_span

__all__ = [
    "CACHE_TTL_1H",
    "MAX_PARSE_ATTEMPTS",
    "ROUTES",
    "InstrumentedAnthropic",
    "ModelRoute",
    "OutputRejectedError",
    "PostgresRedisSpanProcessor",
    "StructuredOutputError",
    "UnitPrice",
    "attributes",
    "build_valuation_system",
    "candidate_span",
    "compute_cost_usd",
    "init_tracing",
    "node_span",
    "tool_span",
    "tracer",
    "unit_price",
]
