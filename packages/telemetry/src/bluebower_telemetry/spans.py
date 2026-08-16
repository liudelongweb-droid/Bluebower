"""节点边界的 span 装饰器。design.md §6.3。

**不用 langchain 的 callback handler**：§12.5 决定模型调用走裸 SDK，callback 协议
看不见这些调用；而节点边界已由本装饰器覆盖，callback 只多给条件边决策与 state diff，
而 §6.2 的 span 树不需要（`needs_research` 已记在 triage span 的输出里）。少一套机制。
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from typing import Any, ParamSpec, TypeVar

from opentelemetry.trace import SpanKind, Status, StatusCode

from . import attributes as A
from .ambient import bind_ids
from .setup import tracer

P = ParamSpec("P")
R = TypeVar("R")


def node_span(name: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """包住一个 LangGraph 节点函数。

    约定：被包的函数第一个位置参数是 `state: CandidateState`，从中提取
    run_id / listing_id 打到 span 上，这样 §6.2 的树能按候选归组。
    """

    def decorator(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            state: Any = args[0] if args else kwargs.get("state")
            with tracer().start_as_current_span(name, kind=SpanKind.INTERNAL) as span:
                if isinstance(state, dict):
                    if run_id := state.get("run_id"):
                        span.set_attribute(A.RUN_ID, str(run_id))
                    if listing_id := state.get("listing_id"):
                        span.set_attribute(A.LISTING_ID, str(listing_id))
                    if plan := state.get("reuse"):
                        span.set_attribute(A.REUSE_REASON, str(getattr(plan, "reason", "")))
                try:
                    return await fn(*args, **kwargs)
                except Exception as exc:
                    span.set_status(Status(StatusCode.ERROR, str(exc)))
                    span.record_exception(exc)
                    raise

        return wrapper

    return decorator


@contextmanager
def candidate_span(run_id: str, listing_id: str, lane: str, reuse_reason: str) -> Generator[Any]:
    """一个候选 = 一棵子树的根（§6.2）。由外层 dispatch 循环开启。

    ⚠️ **必须用 `@contextmanager` 包一层，不能"先 `__enter__()` 再把对象返回"**。
    `start_as_current_span` 给的是 `contextlib` 生成器式的 context manager，
    首次 `__enter__` 会 `del self.args/kwds/func`；调用方再 `with` 一次就会
    `AttributeError: '_AgnosticContextManager' object has no attribute 'args'`，
    并连带把 OTel 的 context token 泄漏到另一个 Context
    （`ValueError: <Token ...> was created in a different Context`）。
    """
    # bind_ids 让 processor 能给 `llm.*` span 补上 run_id —— 那些 span 自己没有，
    # 而它们是唯一带成本的（见 ambient.py）。
    with (
        bind_ids(run_id, listing_id),
        tracer().start_as_current_span(f"candidate({listing_id})", kind=SpanKind.INTERNAL) as span,
    ):
        span.set_attribute(A.RUN_ID, run_id)
        span.set_attribute(A.LISTING_ID, listing_id)
        span.set_attribute(A.LANE, lane)
        span.set_attribute(A.REUSE_REASON, reuse_reason)
        yield span


@contextmanager
def tool_span(tool_name: str) -> Generator[Any]:
    """Research Agent 的工具调用子 span。由 Anthropic wrapper 内部开启。"""
    with tracer().start_as_current_span(f"tool.{tool_name}", kind=SpanKind.INTERNAL) as span:
        span.set_attribute(A.GEN_AI_OPERATION_NAME, A.Operation.EXECUTE_TOOL)
        span.set_attribute(A.GEN_AI_TOOL_NAME, tool_name)
        yield span
