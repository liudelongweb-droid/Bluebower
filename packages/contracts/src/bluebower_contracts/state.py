"""LangGraph 的图状态。design.md §3.1.4。

**每候选一个 thread**：`thread_id = f"{run_id}:{listing_id}"`。
所以 state 只装**一个候选**的工作数据 —— 这是 thread 粒度选择的直接结果：

  - 崩溃损失上界 = 一个候选（且由领域表粗粒度恢复兜底）
  - 预算熔断留在外层确定性代码（一轮一个 thread 的 Send fanout 放不进去，
    因为并行分支只能看到 fanout 之前的 state 快照，累计花费对它们不可见）
  - checkpoint 是 KB 级而非 MB 级

**为什么拆成两层 TypedDict**：类型系统要能区分两种「一定存在」：

  `CandidateInput`（total=True）  外层 dispatch 时就备齐 —— 类型系统可证明
  `CandidateState`（total=False） 节点产出 —— 只由**图的拓扑**保证，类型系统证不了

后者的访问走 `require()`，把「路由错了」这类 bug 变成一条能读懂的报错，
而不是深在某个 prompt 拼接里的 `KeyError`。
"""

from typing import TypedDict, TypeVar

from .agents import ConstraintBreach, ResearchReport, TriageDecision, ValuationResult
from .criteria import CriterionAssessment
from .history import FeedbackEcho
from .listing import MarketContext, NormalizedListing
from .signals import DivergenceSignal, ReusePlan


class CandidateInput(TypedDict):
    """入口即备齐 —— 由外层 dispatch 循环组装，不由任何节点产生。"""

    run_id: str
    listing_id: str
    listing: NormalizedListing
    market: MarketContext | None
    """`None` = 这一轮没有政府基线可用。

    两种来路，处理方式相同：`no_market_baseline` 消融臂刻意不查它，或者这个
    suburb/property_type 在 `market_baseline` 里没有行（新 suburb）。下游一律
    按「这一维没有证据」处理，而**不是**按「偏离为 0」——  后者会把数据缺失
    伪装成「定价精准贴合市场」这个强信号。"""
    reuse: ReusePlan
    """router A 读它决定入口节点。"""


class CandidateState(CandidateInput, total=False):
    """节点产出的部分。

    用 TypedDict 而非 BaseModel：LangGraph 两者都支持，但 TypedDict 序列化进
    checkpoint 更轻，且 `total=False` 让「节点只返回自己那部分」的增量更新自然。
    字段值仍是 Pydantic 模型 —— 校验在契约层，不在 state 层。
    """

    divergence: DivergenceSignal
    """divergence 节点产出；`reuse_divergence` 为真时由外层预填。"""
    triage: TriageDecision
    research: ResearchReport
    result: ValuationResult

    assessments: list[CriterionAssessment]
    """确定性准则判定，由外层在 dispatch 前算好（零模型成本）。

    进 state 而不是让 valuation 自己算：判定需要学区索引与路由结果，那些是**整批**
    准备的（路由按元素计费，必须批量），节点里拿不到也不该拿。"""

    feedback_echo: list[FeedbackEcho]
    """§5.6：这个人对**很像的房子**说过什么。由外层在 dispatch 前检索好。

    与 `assessments` 同一个理由进 state 而不是让节点自己查：节点拿不到仓储，
    而这次检索是一条纯 SQL（零模型成本），本来就该在图外面做完。

    ⚠️ **缺席与空列表是两回事**：`no_feedback_history` 那一臂根本不检索（键不存在），
    而检索了没结果是空列表。两者在 prompt 里长得一样，但在消融表上必须分得开 ——
    所以那一臂靠 `Ablation.feedback_history` 决定查不查，不靠这个键。
    """

    breaches: list[ConstraintBreach]
    """调研之后复核出的硬约束违反项。**非空 ⇒ 不再进 Valuation**。

    放进 state 而不是直接标终态：路由决策要读它，而路由是图的事；
    同时它要进 candidate_state.detail，让「为什么没给它评分」可查。"""

    research_rounds: int
    """§3.4：Valuation → Research 回调每候选最多一次。router D 读它。"""


_T = TypeVar("_T")


def require(state: CandidateState, key: str) -> object:
    """读一个由**图拓扑**（而非类型系统）保证存在的字段。

    路由写错时给出可诊断的报错，而不是让 `KeyError` 出现在某个 prompt 拼接深处。
    """
    if key not in state:
        raise RuntimeError(
            f"state['{key}'] missing at this node — 图的路由与节点期望不一致"
            f"（listing={state.get('listing_id', '?')}）"
        )
    return state[key]  # type: ignore[literal-required]


def require_divergence(state: CandidateState) -> DivergenceSignal:
    value = require(state, "divergence")
    assert isinstance(value, DivergenceSignal)
    return value


def require_triage(state: CandidateState) -> TriageDecision:
    value = require(state, "triage")
    assert isinstance(value, TriageDecision)
    return value


def require_result(state: CandidateState) -> ValuationResult:
    value = require(state, "result")
    assert isinstance(value, ValuationResult)
    return value
