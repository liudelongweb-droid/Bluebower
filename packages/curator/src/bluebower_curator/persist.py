"""persist 节点 —— **唯一提交点**。design.md §3.1.4 / §6.5。

这一个节点写入领域表终态，于是：
  · 「跑到 40/47 被杀不重付前 40 条」由外层查这张表的粗粒度恢复保证
  · checkpoint 只描述**单候选的进程内进度**，语义与领域终态不重叠 ⇒ 无双真相

**事务边界**：span **不进**这个事务（§6.5）。span 边产生边提交，保证进度流
实时性与预算熔断能读到最新累计花费。代价是崩溃时可能有「有 span 无终态」的
孤儿轨迹 —— 但那恰好是抢占发生的证据，而终态机本来就把该候选归为未处理、下轮重试。
"""

from __future__ import annotations

from bluebower_contracts import (
    CandidateState,
    Lane,
    TerminalState,
    require_divergence,
    require_result,
)
from bluebower_memory import Repo
from bluebower_telemetry import attributes, node_span, tracer


@node_span("persist")
async def persist_node(
    state: CandidateState,
    *,
    repo: Repo,
    run_id: str,
    preference_version: int,
    rubric_version: str,
    listing_snapshot_id: int,
    lane: Lane = Lane.INCREMENTAL,
) -> CandidateState:
    result = require_result(state)
    research = state.get("research")

    # 调研独立存表就是为了跨轮复用（§5.1.4）—— 偏好/rubric 变更时只重跑 Valuation
    if research is not None and research.findings:
        await repo.save_research(research, listing_snapshot_id=listing_snapshot_id)

    await repo.save_valuation(
        result,
        divergence=require_divergence(state).model_dump(mode="json"),
        preference_version=preference_version,
        rubric_version=rubric_version,
        listing_snapshot_id=listing_snapshot_id,
    )

    # 降级判定：调研超时/失败用部分数据评分 ⇒ SCORED_DEGRADED（§3.1.2）
    degraded = (research is not None and research.degraded) or result.confidence == "low"
    terminal = TerminalState.SCORED_DEGRADED if degraded else TerminalState.SCORED

    await repo.mark_state(
        state["listing_id"],
        terminal,
        run_id=run_id,
        preference_version=preference_version,
        lane=lane,
        detail=result.needs_more_research,
    )

    span = tracer().start_span("persist.committed")
    span.set_attribute(attributes.TERMINAL_STATE, terminal.value)
    span.set_attribute(attributes.RESEARCH_ROUNDS, state.get("research_rounds", 0))
    span.end()
    return {}  # type: ignore[return-value]
