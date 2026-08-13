"""确定性代码算出的信号、终态、复用计划。全部**不经过模型**。design.md §3.1.2 / §4 / §5.1.4。"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel


class TrendDirection(StrEnum):
    RISING = "rising"
    FLAT = "flat"
    FALLING = "falling"


class DivergenceSignal(BaseModel):
    """§3.4 B 阶段：确定性代码计算，非 LLM。

    §3.1.1 的核心约束：数值部分必须留在代码里 —— 模型算百分比不可靠，
    该数字在看板与 eval 中本来就要用，且保证决策可审计（数字与理由并列可查）。
    """

    asking_vs_median_pct: float | None = None
    """要价相对同区同户型中位价的偏离。**无要价时为 None，不是 0.0。**

    ⚠️ 曾经这里是必填 `float`，理由写的是「政府数据永远可得」—— 那句话说的是
    **中位价**永远可得，漏掉了**要价**可能缺失：拍卖市场大量房源以
    "Expressions of Interest" / "Contact agent" 挂牌，根本不公开数字。

    旧实现在这种情况下填 0.0，与「要价恰好等于中位价」完全无法区分 —— 一个
    「数据缺失」被伪装成了「定价精准贴合市场」这一强信号。真实数据上线后
    Valuation Agent 自己指出了这一点：

      > 表面 divergence_score 0.011、要价 vs 中位价 +0.0% 是**伪信号**……
      > 极可能是系统在缺失报价时以区域中位价自身作占位相减的产物

    模型抓住了，但不能指望它每次都抓住 —— 缺失就该显式表达为缺失。
    """
    asking_vs_avm_pct: float | None = None
    """⚠️ 依赖 Domain Price Estimation package，可能不可得。见 MarketContext.domain_avm_estimate。"""
    trend_direction: TrendDirection
    days_on_market_vs_median: float
    divergence_score: float
    """触发 Research 的阈值依据。Triage（§3.1.1）拿它 + 描述原文做判断。

    ⚠️ 缺失维度贡献 0，与「该维度无偏离」在分数上同形。所以低分有两种含义
    （贴合市场 / 没有证据），判读时必须同时看各字段是否为 None。
    """

    @property
    def median_delta_text(self) -> str:
        """给 prompt 用的渲染。三个 agent 共用一处，保证措辞一致。

        缺失时**明确说出「无公开报价」**而不是显示 0% 或留空 —— 模型需要知道
        这是证据缺口，否则会把它当成「定价精准」这个正向信号来推理。
        """
        if self.asking_vs_median_pct is None:
            return (
                "no public asking price (Expressions of Interest / contact agent) "
                "— deviation cannot be computed"
            )
        return f"{self.asking_vs_median_pct:+.1f}%"


class TerminalState(StrEnum):
    """§3.1.2 候选终态机 —— 穷尽且互斥。

    ⚠️ 终态是**相对于某个偏好版本**终止的，不是绝对终止。
    判定「已终态可跳过」= 处于本枚举之一 AND preference_version == 当前 AND
    §5.1.4 失效查询未命中。
    """

    SCORED = "SCORED"
    SKIPPED_HARD_FILTER = "SKIPPED_HARD_FILTER"
    SCORED_DEGRADED = "SCORED_DEGRADED"
    FAILED = "FAILED"
    DEFERRED_BUDGET = "DEFERRED_BUDGET"


class Lane(StrEnum):
    """§3.1.4：两条 lane 的优先级不能颠倒。

    增量是时间敏感的（拍卖市场，好房源数天内即有 offer）；存量重评不是。
    一次偏好放宽可能产生比日常批次大 10–40 倍的重评集合。
    """

    INCREMENTAL = "incremental"
    """NEW / PRICE_DROP。走 Service Bus 队列，优先。"""
    BACKFILL = "backfill"
    """存量重评。由 §5.1.4 的失效查询驱动，不入队，用剩余预算。"""


StaleReason = Literal[
    "new",
    "listing_changed",
    "preference_change",
    "quarterly_baseline",
    "rubric_change",
    "ttl_expired",
]


class ReusePlan(BaseModel):
    """§5.1.4：外层失效查询算出 → 决定图的入口节点（router A）。

    复用依据：改预算不会改变「这套房临主干道」这个事实，改 rubric 也不会。
    divergence 是确定性算术，只受要价与市场基线影响；
    research 产出的是房源客观事实，只受房源本身变化影响。
    """

    reuse_divergence: bool
    reuse_research: bool
    reason: StaleReason
    stale_for_hours: float | None = None
    """`now() - GREATEST(各输入源 changed_at)`。存量 lane 的排序键。
    整数版本号算不出这个数 —— 这是选时间戳形式的收益之一。"""

    force_full: bool = False
    """手动开关：新 rubric 引入了旧 research 未覆盖的维度时强制完整重评。"""

    @classmethod
    def from_staleness(
        cls,
        *,
        never_scored: bool,
        listing_stale: bool,
        pref_stale: bool,
        baseline_stale: bool,
        rubric_stale: bool,
        ttl_expired: bool,
        stale_for_hours: float | None = None,
        force_full: bool = False,
    ) -> "ReusePlan":
        """§5.1.4 的映射表，确定性代码。优先级由「失效范围大小」决定。"""
        if force_full or never_scored or ttl_expired:
            return cls(
                reuse_divergence=False,
                reuse_research=False,
                reason="new" if never_scored else "ttl_expired",
                stale_for_hours=stale_for_hours,
                force_full=force_full,
            )
        if listing_stale:
            # 要价变了 → divergence 失效；描述可能变 → 保守重跑 Triage
            return cls(
                reuse_divergence=False,
                reuse_research=False,
                reason="listing_changed",
                stale_for_hours=stale_for_hours,
            )
        if baseline_stale:
            # 市场基线变了 → 重算 divergence，但房源事实未变 → 跳过 triage/research
            return cls(
                reuse_divergence=False,
                reuse_research=True,
                reason="quarterly_baseline",
                stale_for_hours=stale_for_hours,
            )
        # pref / rubric：divergence 是纯算术与二者无关；research 是客观事实
        # → 只重跑 Valuation。rubric 这一条对成本影响很大（Prompt CI 会频繁触发）。
        return cls(
            reuse_divergence=True,
            reuse_research=True,
            reason="rubric_change" if rubric_stale else "preference_change",
            stale_for_hours=stale_for_hours,
        )


class StaleCandidate(BaseModel):
    """§5.1.4 失效查询的一行输出 → 外层第 ❷ 步映射为 ReusePlan。"""

    listing_id: str
    lane: Lane
    plan: ReusePlan
