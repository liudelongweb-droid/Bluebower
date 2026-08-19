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

from .constraints import breach_detail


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
    criterion_set_version: int | None = None,
) -> CandidateState:
    research = state.get("research")

    # 调研独立存表就是为了跨轮复用（§5.1.4）—— 偏好/rubric 变更时只重跑 Valuation。
    # ⚠️ **被判不合格的候选也要存**：那份调研已经花过钱，而下一版偏好里它可能
    # 不再违反任何约束（用户删掉了那条红线），届时可以直接复用。
    if research is not None and research.findings:
        await repo.save_research(research, listing_snapshot_id=listing_snapshot_id)

    # 调研查出的事实违反了硬约束 ⇒ 不评分，只留下终态与原因（§3.1.2）。
    # 这一步必须在 `require_result` **之前**：这条路径上根本没有 ValuationResult，
    # 那正是它省下 Opus 那次调用的方式。
    breaches = state.get("breaches") or []
    if breaches:
        await repo.mark_state(
            state["listing_id"],
            TerminalState.DISQUALIFIED_BY_RESEARCH,
            run_id=run_id,
            preference_version=preference_version,
            lane=lane,
            detail=breach_detail(breaches),
        )
        # 这条 span 与正常路径同名同属性 —— `/api/runs` 是按它的 terminal_state
        # 属性统计的，少了它这次拦截在运行汇总里会凭空消失。
        span = tracer().start_span("persist.committed")
        span.set_attribute(attributes.TERMINAL_STATE, TerminalState.DISQUALIFIED_BY_RESEARCH.value)
        span.set_attribute(attributes.RESEARCH_ROUNDS, state.get("research_rounds", 0))
        span.end()
        return {}  # type: ignore[return-value]

    result = require_result(state)

    # 完整判定集（确定性 + 模型的 semantic）覆盖写入。外层 dispatch 已经先存过
    # 一次确定性部分 —— 那一次是为了让模型调用失败的候选也留下痕迹；这一次才是
    # fit_score 真正的依据，两次同版本同房源，`save_assessments` 先删后插。
    if criterion_set_version is not None and (assessments := state.get("assessments")):
        await repo.save_assessments(
            state["listing_id"],
            assessments,
            run_id=run_id,
            criterion_set_version=criterion_set_version,
        )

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
