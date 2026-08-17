"""A 阶段硬过滤 + B 阶段信号对账。**全部确定性代码，零模型调用**。design.md §3.4。

§3.1.1 的核心约束：数值部分必须留在代码里 ——
  · 模型算百分比不可靠（把 22.4% 算好再递给它）
  · 该数字在看板与 eval 中本来就要用
  · 保证决策可审计（数字与理由并列可查）
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from bluebower_contracts import (
    CandidateState,
    DivergenceSignal,
    MarketContext,
    NormalizedListing,
    TrendDirection,
    UserPreference,
)
from bluebower_telemetry import node_span

# 挂牌天数的区域中位数。真实值应从历史快照算，这里给一个墨尔本的经验默认。
DEFAULT_MEDIAN_DAYS_ON_MARKET = 30.0


# ══════════════════════════════════════════════ A 阶段：硬过滤
def passes_hard_filter(listing: dict[str, Any], pref: UserPreference) -> tuple[bool, str]:
    """§5.1.2 的免费前置 pass 也调用它 —— **重放硬过滤不花模型费**。

    方向不对称：
      · 收窄（删 suburb / 提高最小房数 / 加 negative constraint）
        ⇒ 大批已评分房源现在不合格 ⇒ 免费清出，减少后续负担
      · 放宽（预算上调 / 加 suburb）
        ⇒ 之前 SKIPPED_HARD_FILTER 的房源现在合格，且**没有 ResearchReport 可复用**
        ⇒ 最贵的情况，但这正是 §5.1 第 3 条存在的理由：发现被遗漏的候选
    """
    price = listing.get("asking_price")
    if price is not None:
        if price > pref.budget_max:
            return False, f"asking {price} > budget_max {pref.budget_max}"
        if pref.budget_min is not None and price < pref.budget_min:
            return False, f"asking {price} < budget_min {pref.budget_min}"

    if listing["beds"] < pref.min_beds:
        return False, f"beds {listing['beds']} < {pref.min_beds}"
    if listing["baths"] < pref.min_baths:
        return False, f"baths {listing['baths']} < {pref.min_baths}"
    if listing["property_type"] not in {t.value for t in pref.property_types}:
        return False, f"property_type {listing['property_type']} not wanted"
    if pref.target_suburbs and listing["suburb"] not in pref.target_suburbs:
        return False, f"suburb {listing['suburb']} not in target list"
    if pref.min_land_size_sqm is not None:
        size = listing.get("land_size_sqm")
        if size is not None and size < pref.min_land_size_sqm:
            return False, f"land {size} < {pref.min_land_size_sqm}"

    description = (listing.get("description") or "").lower()
    for keyword in pref.blacklist_keywords:
        if keyword.lower() in description:
            return False, f"blacklist keyword: {keyword}"

    return True, "passed"


# ══════════════════════════════════════════════ B 阶段：信号对账
def compute_divergence(
    listing: NormalizedListing,
    market: MarketContext | None,
    *,
    median_days_on_market: float = DEFAULT_MEDIAN_DAYS_ON_MARKET,
) -> DivergenceSignal:
    """量化矛盾。模型只负责**解释**这个矛盾，不负责算它。

    `market` 为 `None` 有两种来路，处理方式相同：`no_market_baseline` 消融臂刻意
    不查基线，或者这个 suburb 在 `market_baseline` 里没有行。此时**两条市场维度
    一并变成 None、趋势记 FLAT**，divergence 退化成只看挂牌时长 —— 那正是这一臂
    要测的东西：政府数据拿掉之后还剩多少判断力。

    ⚠️ 缺基线时**不能把偏离填 0**，理由与无要价那条完全相同（见下）。
    """
    asking = listing.asking_price
    median = market.vic_median_price if market else None

    # ⚠️ 无要价 ⇒ None，**不能填 0.0**。0.0 与「要价恰好等于中位价」不可区分，
    # 会把「数据缺失」伪装成「定价精准贴合市场」这个强信号（见 DivergenceSignal 的说明）。
    asking_vs_median = ((asking - median) / median) if asking and median else None

    # AVM 可能不可得（Price Estimation 是 Domain 的独立 package）。
    # None 时 §2.3 退化为「要价 vs 政府基线 + Research 调研发现」——
    # 第三源从「另一个算法的意见」变成「agent 自己查出来的事实」，亮点仍成立。
    asking_vs_avm = None
    if asking and market and market.domain_avm_estimate:
        asking_vs_avm = (asking - market.domain_avm_estimate) / market.domain_avm_estimate

    trend = market.vic_median_trend_4q if market else 0.0
    direction = (
        TrendDirection.RISING
        if trend > 0.02
        else TrendDirection.FALLING
        if trend < -0.02
        else TrendDirection.FLAT
    )

    days_listed = (datetime.now(UTC) - listing.listed_at).days
    dom_ratio = days_listed / median_days_on_market if median_days_on_market else 0.0

    # divergence_score：各信号绝对偏离的加权和。阈值化后作为 Triage 的输入之一。
    # 刻意简单且可解释 —— 它要出现在看板上并被人核对。
    # 缺失项贡献 0 —— 但那表示「这一维没有证据」，不是「这一维没有偏离」。
    # 二者在 score 上同形，所以 Triage 必须同时看 `asking_vs_median_pct is None`
    # 才能区分「定价贴合市场」和「根本没有报价」。
    score = (
        (abs(asking_vs_median) * 2.0 if asking_vs_median is not None else 0.0)
        + (abs(asking_vs_avm) * 1.5 if asking_vs_avm is not None else 0.0)
        + abs(trend) * 1.0
        + max(0.0, dom_ratio - 1.0) * 0.5
    )

    return DivergenceSignal(
        asking_vs_median_pct=(
            round(asking_vs_median * 100, 1) if asking_vs_median is not None else None
        ),
        asking_vs_avm_pct=round(asking_vs_avm * 100, 1) if asking_vs_avm is not None else None,
        trend_direction=direction,
        days_on_market_vs_median=round(dom_ratio, 2),
        divergence_score=round(score, 3),
    )


@node_span("divergence")
async def divergence_node(state: CandidateState) -> CandidateState:
    """图的第一个节点（router A 的两个出口之一）。无模型调用。"""
    listing = state["listing"]
    market = state["market"]
    return {"divergence": compute_divergence(listing, market)}  # type: ignore[return-value]
