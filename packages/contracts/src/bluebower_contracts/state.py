"""LangGraph 的图状态。design.md §3.1.4。

**每候选一个 thread**：`thread_id = f"{run_id}:{listing_id}"`。
所以 state 只装**一个候选**的工作数据 —— 这是 thread 粒度选择的直接结果：

  - 崩溃损失上界 = 一个候选（且由领域表粗粒度恢复兜底）
  - 预算熔断留在外层确定性代码（一轮一个 thread 的 Send fanout 放不进去，
    因为并行分支只能看到 fanout 之前的 state 快照，累计花费对它们不可见）
  - checkpoint 是 KB 级而非 MB 级
"""

from typing import TypedDict

from .agents import ResearchReport, TriageDecision, ValuationResult
from .listing import MarketContext, NormalizedListing
from .signals import DivergenceSignal, ReusePlan


class CandidateState(TypedDict, total=False):
    """一个候选在图里流动的状态。

    用 TypedDict 而非 BaseModel：LangGraph 两者都支持，但 TypedDict 序列化进
    checkpoint 更轻，且 `total=False` 让「节点只返回自己那部分」的增量更新自然。
    字段值仍是 Pydantic 模型 —— 校验在契约层，不在 state 层。
    """

    # ---- 入口即备齐（外层组装，不由节点产生）----
    run_id: str
    listing_id: str
    listing: NormalizedListing
    market: MarketContext
    reuse: ReusePlan
    """router A 读它决定入口节点。"""

    # ---- 节点产出 ----
    divergence: DivergenceSignal
    """divergence 节点。确定性代码，无模型调用。复用时由外层预填。"""
    triage: TriageDecision
    research: ResearchReport
    result: ValuationResult

    # ---- 环路护栏 ----
    research_rounds: int
    """§3.4：Valuation → Research 回调每候选最多一次。router D 读它。"""
