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
    """A 阶段前置 pass 淘汰 —— **只看库里已有的字段**，零模型成本。"""
    DISQUALIFIED_BY_RESEARCH = "DISQUALIFIED_BY_RESEARCH"
    """调研**查出来**的事实违反了硬约束，于是不再评分。

    与 `SKIPPED_HARD_FILTER` 是两回事，分开是刻意的：前者是「一开始就知道不合格」
    （预算、房数、面积这些库里有的字段），后者是「查了才知道」（临主干道、
    遗产叠加层、洪水区）。合并成一个状态会让「调研到底带来了什么」无法回答 ——
    而那恰恰是这套系统里最贵的一步要证明的东西。

    ⚠️ 到这一步 research 已经花过钱了，所以**调研结果照常入库**：它对下一版偏好
    仍然可复用（§5.1.4），只是这一版不给它评分。省下的是后面那次 Valuation。
    """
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
    # 准则集换版本。与 rubric_change 同一档复用（只重跑 Valuation），分开归因是
    # 因为「曲线为什么跳变」要能区分改了 prompt 和改了准则。
    # ⚠️ 只能用 # 注释：在 Literal 的元素之间写字符串字面量，那串字会**变成联合的
    # 一个成员** —— 相邻字符串在 Python 里自动拼接，紧跟其后的 "ttl_expired" 会被
    # 粘进同一个字面量，于是 Literal 里既多了一个假成员，又少了 ttl_expired。
    "criteria_change",
    "ttl_expired",
    # 显式要求重评（界面上的 Run now / 入队但并不 stale 的房源）。
    # ⚠️ 不能借用 "ttl_expired"：那会让 candidate_state 上的归因说谎 ——
    # 「30 天没重评过」与「人点了按钮」在成本复盘时是两件完全不同的事。
    "forced",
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
        criteria_stale: bool = False,
        ttl_expired: bool,
        stale_for_hours: float | None = None,
        force_full: bool = False,
    ) -> "ReusePlan":
        """§5.1.4 的映射表，确定性代码。优先级由「失效范围大小」决定。"""
        if force_full or never_scored or ttl_expired:
            return cls(
                reuse_divergence=False,
                reuse_research=False,
                reason="new" if never_scored else "ttl_expired" if ttl_expired else "forced",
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
        # pref / rubric / criteria：divergence 是纯算术，与三者都无关；research 是
        # 客观事实 → 只重跑 Valuation。rubric 与 criteria 这两条对成本影响很大
        # （Prompt CI 与准则编辑都会频繁触发）。
        #
        # 准则失效落在这一档而不是 force_full：改一条准则不会让「这套房子多大、
        # 中介怎么写的、调研查到了什么」这些事实变化，只是重新判定与重新解释。
        reason = (
            "criteria_change"
            if criteria_stale
            else "rubric_change"
            if rubric_stale
            else "preference_change"
        )
        return cls(
            reuse_divergence=True,
            reuse_research=True,
            reason=reason,
            stale_for_hours=stale_for_hours,
        )


class StaleCandidate(BaseModel):
    """§5.1.4 失效查询的一行输出 → 外层第 ❷ 步映射为 ReusePlan。"""

    listing_id: str
    lane: Lane
    plan: ReusePlan
