"""Valuation Agent。design.md §3.4。

三阶段：
  A（确定性代码）  硬过滤 —— 已在 divergence.py，且外层做过前置 pass
  B（确定性代码）  信号对账 —— divergence.py
  C（LLM，本文件）  解释矛盾 + 结合检索出的历史相似房源输出结构化评分

**输出强制 JSON schema，禁止自由文本。**
**可回调 Research**：证据不足以解释矛盾时主动请求补充调研 —— 真正的 agent 间协作。
回调上限每候选一轮（router D 守）。
"""

from __future__ import annotations

from typing import Any

from bluebower_contracts import (
    CandidateState,
    UserPreference,
    ValuationResult,
    ValuationRubric,
    require_divergence,
)
from bluebower_telemetry import ROUTES, InstrumentedAnthropic, build_valuation_system, node_span

_TASK = """给这套房源打两个**正交**的分数。

## fit_score（0–100）—— 多符合买家偏好
户型、区域、通勤、negative constraints。与价格无关。

## value_score（0–100）—— 价格相对市场证据有多划算
以区域成交基线与趋势为准，结合调研发现解释或推翻表面的偏离。

两个分数不能合并：一套房可以「很划算但户型一般」，也可以「完美符合但挂高了」——
这是两种不同的通知，理由不同、反应也不同。

## 分数必须绝对，不能相对于本批其他房源
同一套房在不同批次、不同轮次评出的分数要可比（去重规则依赖「较上次提高 +10」，
且库中并存来自十几个批次的分数并被一起排序）。严格按 rubric 的锚点打分。

## 若证据不足以解释矛盾
把需要补充调研的具体问题写进 needs_more_research，并把 confidence 设为 low。
**只会给你一次补充机会** —— 第二次仍不确定就以当前证据评分。
"""


def _user_prompt(state: CandidateState) -> str:
    listing = state["listing"]
    div = require_divergence(state)
    research = state.get("research")

    research_block = "（本次未做调研 —— 分诊判定不需要，或复用了既有调研）"
    if research is not None:
        findings = "\n".join(
            f"- {f.claim}（来源 {f.source}，置信 {f.confidence}）" for f in research.findings
        )
        research_block = f"""调研置信度：{research.confidence}{"（已降级）" if research.degraded else ""}
发现：
{findings or "（无）"}
溢价归因：{", ".join(research.premium_attribution) or "（无）"}
red flags：{", ".join(research.red_flags) or "（无）"}
未解决的问题：{", ".join(research.unresolved_questions) or "（无）"}"""

    avm = (
        f"要价 vs Domain AVM：{div.asking_vs_avm_pct:+.1f}%"
        if div.asking_vs_avm_pct is not None
        else "Domain AVM：不可得 —— 以政府基线与调研发现作为对照源"
    )

    return f"""## 房源
{listing.address}，{listing.suburb}
{listing.beds} 卧 {listing.baths} 卫 {listing.carspaces} 车位，类型 {listing.property_type}
土地 {listing.land_size_sqm or "未列出"} sqm
要价：{f"AUD {listing.asking_price:,}" if listing.asking_price else listing.price_guide_text or "未标价"}
{"拍卖日：" + listing.auction_date.isoformat() if listing.auction_date else ""}

## 量化矛盾（代码算好）
要价 vs 区域同户型中位价：{div.asking_vs_median_pct:+.1f}%
{avm}
区域四季度趋势：{div.trend_direction}
挂牌天数 / 区域中位：{div.days_on_market_vs_median:.2f}
divergence_score：{div.divergence_score}

## 调研
{research_block}

## 描述原文
{listing.description or "（无描述）"}

{_TASK}
"""


@node_span("valuation")
async def valuation_node(
    state: CandidateState,
    *,
    client: InstrumentedAnthropic,
    preference: UserPreference,
    rubric: ValuationRubric,
    comparisons: list[Any] | None = None,
) -> CandidateState:
    # 稳定前缀（偏好画像 + rubric + suburb 基线）打 cache_control，
    # 单套房源数据放其后 —— 一批 20 套是 20 次调用共享同一前缀（§13）
    system = build_valuation_system(preference, rubric, state["market"])

    result = await client.parse(
        route=ROUTES["valuation"],
        output_format=ValuationResult,
        system=system,
        messages=[{"role": "user", "content": _user_prompt(state)}],
        span_name="llm.valuation",
    )

    # listing_id 由代码回填 —— 不信任模型复述标识符
    result = result.model_copy(update={"listing_id": state["listing_id"]})
    if comparisons:
        result = result.model_copy(update={"comparisons": comparisons})
    return {"result": result}  # type: ignore[return-value]
