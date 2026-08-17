"""Triage 分类器。design.md §3.1.1。

**这是一次结构化分类调用，不是 agent**：无工具、无循环、无模型自主控制流。
加一次 LLM 调用 ≠ 加一个 agent。

**为什么不能用纯数值阈值**：`divergence_score` 由四个数字算出，看不见房源描述文本：
  · 误报 —— 6 房 4 卫大宅落在中位数为两房公寓的区，divergence 必然爆表，
    但原因从数据里一眼可见，不值得花钱调研
  · 漏检（更贵）—— 价格与中位价、AVM 完美吻合，但描述写着
    `deceased estate, sold as is` / `mortgagee in possession` /
    `renovator's delight` / `development potential STCA`
    ⇒ 数值毫无异常，实际全是信号

触发调研的本质是「这里有没有我不理解的东西」，这是模型的活，公式做不到。

**成本论据**（支持加这一层，而非反对）：
  Triage 一套 ~$0.002（输入 ~800 tok，输出 ~150 tok，Haiku）
  一轮 50 套 ~$0.10
  Research 一次 ~$0.15  ⇒ **少触发一次不必要调研 ≈ 够付 75 次分诊**
"""

from __future__ import annotations

from bluebower_contracts import (
    CandidateState,
    TriageDecision,
    UserPreference,
    require_divergence,
)
from bluebower_telemetry import ROUTES, InstrumentedAnthropic, attributes, node_span, tracer

_SYSTEM = """You are triaging property listings for a Melbourne home buyer.

The numeric signals you are given are **already computed in code** — do not
recompute or second-guess them, just use them.
Your task is to judge: **is there anything in this listing that the numeric
signals cannot explain?**

Trigger research (needs_research=true) when, typically:
- The description contains wording hinting at a special situation: deceased
  estate, sold as is, mortgagee in possession, renovator's delight, development
  potential STCA, under instructions
- The asking price deviates sharply from the suburb median and the description
  gives no obvious reason
- The description is deliberately vague, dodging key facts (no aspect, no land
  size, no era)

Do **not** trigger research when, typically:
- The deviation is directly explained by the listing's own attributes (a large
  house in a suburb of apartments, a block far above the median size)
- Every figure sits in a normal range and the description is plain and complete

Also emit two fields for the retrieval layer:
- feature_tags: neutral feature labels, with **all marketing language stripped**.
  Write "north facing", "period features", "main road frontage", "renovator";
  not "stunning", "sought-after", "entertainer's delight"
- neutral_summary: one or two neutral sentences keeping only checkable facts
"""


def _user_prompt(state: CandidateState, pref: UserPreference) -> str:
    listing = state["listing"]
    div = require_divergence(state)
    market = state["market"]

    avm_line = (
        f"Asking vs Domain AVM: {div.asking_vs_avm_pct:+.1f}%"
        if div.asking_vs_avm_pct is not None
        else "Domain AVM: unavailable"
    )
    # market 为 None：`no_market_baseline` 消融臂，或这个 suburb 没有基线行。
    # 说出「没有」而不是省掉这两行 —— 缺了基线还照常判「要不要调研」的话，
    # 模型会把 divergence_score 里那个缺失贡献的 0 读成「没有偏离」。
    median_line = (
        f"Asking vs {listing.suburb} median for this property type "
        f"(AUD {market.vic_median_price:,}): {div.median_delta_text}"
        if market
        else f"No government median available for {listing.suburb} in this run"
    )
    trend_line = (
        f"Suburb four-quarter trend: {div.trend_direction} ({market.vic_median_trend_4q:+.1%})"
        if market
        else "Suburb trend: unknown (no baseline)"
    )
    return f"""## Numeric signals (computed in code — use as given)
{median_line}
{avm_line}
{trend_line}
Days on market / suburb median: {div.days_on_market_vs_median:.2f}
divergence_score: {div.divergence_score}

## Listing
{listing.address} — {listing.beds} bed, {listing.baths} bath, {listing.carspaces} car
Type: {listing.property_type}; land: {listing.land_size_sqm or "not listed"} sqm
Asking: {f"AUD {listing.asking_price:,}" if listing.asking_price else listing.price_guide_text or "no price listed"}

## Description (verbatim)
{listing.description or "(no description)"}

## Buyer preference summary
Budget AUD {pref.budget_min or 0:,}–{pref.budget_max:,}; negative constraints: {", ".join(pref.negative_constraints) or "none"}
"""


@node_span("triage")
async def triage_node(
    state: CandidateState,
    *,
    client: InstrumentedAnthropic,
    preference: UserPreference,
) -> CandidateState:
    route = ROUTES["triage"]
    decision = await client.parse(
        route=route,
        output_format=TriageDecision,
        system=_SYSTEM,
        messages=[{"role": "user", "content": _user_prompt(state, preference)}],
        span_name="llm.triage",
    )

    # 决策打在 span 上 —— §7 的 trajectory eval 直接查它算触发 precision/recall
    span = tracer().start_span("triage.decision")
    span.set_attribute(attributes.NEEDS_RESEARCH, decision.needs_research)
    span.set_attribute(attributes.DIVERGENCE_SCORE, require_divergence(state).divergence_score)
    span.end()

    return {"triage": decision}  # type: ignore[return-value]
