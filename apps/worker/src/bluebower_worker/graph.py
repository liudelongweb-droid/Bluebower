"""内层 LangGraph。design.md §3.1.4。

  节点   divergence · triage · research · constraints · valuation · persist

  边     START      ─⟨A⟩→ divergence | valuation     A: 按 ReusePlan 选入口
         divergence ─⟨B⟩→ triage | valuation         B: reuse_research 决定是否跳过调研
         triage     ─⟨C⟩→ research | valuation       C: needs_research 决定
         research   ────→ constraints                 复核调研查出的事实
         constraints─⟨E⟩→ valuation | persist         E: 违反硬约束则不再评分
         valuation  ─⟨D⟩→ research | persist         D: 回调，每候选最多一次（§3.4）
         persist    ────→ END                        唯一提交点

**一张图，不是 N 张小图。** 四种失效原因意味着三四种跳过组合，多图方案的
组合会持续增长；且「哪张图」的映射逻辑会与 §5.1.4 的映射表重复维护。
trace 的可读性靠在 candidate span 上打 `reuse.reason` 属性解决 ——
且 research/triage 子 span 的**缺失本身就是可见的**。

⚠️ 光有 START router 不够：`divergence` 的出边也必须是条件边。因为
「季度数据落地」要*重算 divergence 但跳过 triage/research* —— 入口选对了，
后面的路径还得能分叉。
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Any, Literal

from bluebower_contracts import (
    Ablation,
    CandidateState,
    ConstraintCheck,
    CriterionSet,
    Lane,
    UserPreference,
    ValuationRubric,
    require_result,
    require_triage,
)
from bluebower_curator import (
    check_constraints,
    divergence_node,
    persist_node,
    research_node,
    triage_node,
    valuation_node,
)
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

if TYPE_CHECKING:
    from bluebower_memory import Repo
    from bluebower_telemetry import InstrumentedAnthropic


# ══════════════════════════════════════════════════════════ 四个 router
def route_entry(state: CandidateState) -> Literal["divergence", "valuation"]:
    """router A —— 按 ReusePlan 选入口。

    `reuse_divergence` 为真意味着要价与市场基线都没变（只是偏好或 rubric 变了），
    divergence 是纯算术因此仍然有效 ⇒ 直接进 valuation。
    """
    plan = state["reuse"]
    return "valuation" if plan.reuse_divergence else "divergence"


def route_after_divergence(state: CandidateState) -> Literal["triage", "valuation"]:
    """router B —— 季度数据落地的情形在这里跳过 triage/research。

    市场基线变了 ⇒ divergence 要重算；但房源的客观事实没变 ⇒ research 可复用。
    """
    return "valuation" if state["reuse"].reuse_research else "triage"


def route_after_triage(
    state: CandidateState, *, ablation: Ablation | None = None
) -> Literal["research", "valuation"]:
    """router C —— 触发调研的决策由 Triage 分类器做出，Orchestrator 只执行。

    ⚠️ `fixed_depth` 消融臂在这里**绕过 Triage 的判断**，每个候选都去调研。
    这一臂对照的正是「触发与深度都归模型」与「两者都写死」，所以绕过是这条
    对照的定义本身，不是一个开关上的便利。默认（`ablation=None`）行为不变。
    """
    if ablation is not None and ablation.fixed_depth:
        return "research"
    return "research" if require_triage(state).needs_research else "valuation"


def route_after_valuation(state: CandidateState) -> Literal["research", "persist"]:
    """router D —— agent 间协作的环路护栏。

    §3.4：**每个候选最多一轮回调**。否则「拿到调研仍不确定 → 再要一次」会成环。
    第二次仍不确定则以当前证据评分并标低置信度（valuation 的 prompt 里已说明）。
    """
    result = require_result(state)
    if result.needs_more_research and state.get("research_rounds", 0) == 0:
        return "research"
    return "persist"


def route_after_constraints(state: CandidateState) -> Literal["valuation", "persist"]:
    """router E —— **业务级重路由**：调研查出的事实能改变路径，不只是改变分数。

    在此之前，一套被证实「临主干道」（而用户明写着不要）的房源，仍然会走完
    Valuation（Opus，$0.078），带着一个略低的分数出现在看板上。红旗只是拼进
    prompt 的一段文本，不是一个决策。

    ⚠️ 这条边与 A 阶段硬过滤的区别是**信息来源**，不是判据：那一步看库里已有的
    字段，这一步看刚刚查出来的事实。两者的终态因此分开
    （`SKIPPED_HARD_FILTER` / `DISQUALIFIED_BY_RESEARCH`）——  合并之后
    「调研到底带来了什么」就无法回答。
    """
    return "persist" if state.get("breaches") else "valuation"


# ══════════════════════════════════════════════════════════ 装配
def build_graph(
    *,
    client: InstrumentedAnthropic,
    repo: Repo,
    tools: list[Any],
    preference: UserPreference,
    rubric: ValuationRubric,
    criteria: CriterionSet | None = None,
    run_id: str,
    listing_snapshot_id: int,
    checkpointer: BaseCheckpointSaver[Any],
    lane: Lane = Lane.INCREMENTAL,
    ablation: Ablation | None = None,
) -> CompiledStateGraph[CandidateState, Any, Any, Any]:
    """依赖用 partial 注入，返回**已编译**的图。

    LangGraph 的节点签名是 `(state) -> partial state`，所以依赖只能通过闭包或
    partial 传 —— 这里选 partial 因为它让节点函数本身保持可单测（直接传 mock）。

    每候选重建一次图。看似浪费，实则廉价（纯 Python 对象），换来两个好处：
    `preference` / `rubric` 快照绑定到本轮，`listing_snapshot_id` 直接闭包捕获 ——
    不需要在图对象上挂一个可变字典当旁路通道。
    """

    async def _persist(state: CandidateState) -> CandidateState:
        return await persist_node(
            state,
            repo=repo,
            run_id=run_id,
            preference_version=preference.version,
            rubric_version=rubric.version_hash,
            listing_snapshot_id=listing_snapshot_id,
            lane=lane,
            criterion_set_version=criteria.version if criteria else None,
        )

    g = StateGraph(CandidateState)
    g.add_node("divergence", divergence_node)
    g.add_node("triage", functools.partial(triage_node, client=client, preference=preference))
    ablation = ablation or Ablation()
    g.add_node(
        "research",
        functools.partial(
            research_node, client=client, tools=tools, fixed_depth=ablation.fixed_depth
        ),
    )
    g.add_node(
        "valuation",
        functools.partial(
            valuation_node,
            client=client,
            preference=preference,
            rubric=rubric,
            criteria=criteria,
        ),
    )

    async def _constraints(state: CandidateState) -> CandidateState:
        """调研之后的硬约束复核。没有约束或调研为空时不调模型（见 check_constraints）。"""
        research = state.get("research")
        check = (
            await check_constraints(research, preference, client=client)
            if research is not None
            else ConstraintCheck()
        )
        return {"breaches": check.breaches}  # type: ignore[return-value]

    g.add_node("constraints", _constraints)
    g.add_node("persist", _persist)

    g.add_conditional_edges(START, route_entry, ["divergence", "valuation"])
    g.add_conditional_edges("divergence", route_after_divergence, ["triage", "valuation"])
    g.add_conditional_edges(
        "triage",
        functools.partial(route_after_triage, ablation=ablation),
        ["research", "valuation"],
    )
    g.add_edge("research", "constraints")
    g.add_conditional_edges("constraints", route_after_constraints, ["valuation", "persist"])
    g.add_conditional_edges("valuation", route_after_valuation, ["research", "persist"])
    g.add_edge("persist", END)

    return g.compile(checkpointer=checkpointer)


def thread_id(run_id: str, listing_id: str) -> str:
    """§3.1.4：**每候选一个 thread**。thread 粒度 = 崩溃时的工作损失上界。

    一轮一个 thread 会把 47 个候选的命运绑在一个 checkpoint blob 上，而且
    预算熔断放不进去 —— `Send` 一次性 fanout 后各并行分支只能看到 fanout
    之前的 state 快照，累计花费对它们不可见。
    """
    return f"{run_id}:{listing_id}"
