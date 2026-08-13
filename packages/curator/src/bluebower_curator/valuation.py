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

_TASK = """Give this listing two **orthogonal** scores.

## fit_score (0–100) — how well it matches the buyer's preferences
Layout, suburb, commute, negative constraints. Independent of price.

## value_score (0–100) — how good the price is against market evidence
Judge against the suburb sales baseline and trend, using the research findings to
explain or refute the apparent deviation.

The two scores must not be merged: a property can be "great value but an
indifferent layout", or "a perfect match but overpriced" — those are two
different notifications, with different reasons and different responses.

## Scores must be absolute, never relative to the other listings in this batch
Scores for the same property across different batches and different runs have to
be comparable (the dedup rule depends on "+10 above last time", and scores from a
dozen batches coexist in the database and get ranked together). Score strictly
against the rubric anchors.

## If the evidence is not enough to explain the contradiction
Write the specific questions needing further research into needs_more_research
and set confidence to low.
**You get only one such follow-up** — if you are still unsure the second time,
score on the evidence you have.
"""


def _user_prompt(state: CandidateState) -> str:
    listing = state["listing"]
    div = require_divergence(state)
    research = state.get("research")

    research_block = (
        "(No research this time — triage judged it unnecessary, or existing research was reused.)"
    )
    if research is not None:
        findings = "\n".join(
            f"- {f.claim} (source {f.source}, confidence {f.confidence})" for f in research.findings
        )
        research_block = f"""Research confidence: {research.confidence}{" (degraded)" if research.degraded else ""}
Findings:
{findings or "(none)"}
Premium attribution: {", ".join(research.premium_attribution) or "(none)"}
Red flags: {", ".join(research.red_flags) or "(none)"}
Unresolved questions: {", ".join(research.unresolved_questions) or "(none)"}"""

    avm = (
        f"Asking vs Domain AVM: {div.asking_vs_avm_pct:+.1f}%"
        if div.asking_vs_avm_pct is not None
        else "Domain AVM: unavailable — use the government baseline and the "
        "research findings as the comparison source"
    )

    return f"""## Listing
{listing.address}, {listing.suburb}
{listing.beds} bed, {listing.baths} bath, {listing.carspaces} car; type {listing.property_type}
Land {listing.land_size_sqm or "not listed"} sqm
Asking: {f"AUD {listing.asking_price:,}" if listing.asking_price else listing.price_guide_text or "no price listed"}
{"Auction date: " + listing.auction_date.isoformat() if listing.auction_date else ""}

## Quantified contradiction (computed in code)
Asking vs suburb median for this property type: {div.median_delta_text}
{avm}
Suburb four-quarter trend: {div.trend_direction}
Days on market / suburb median: {div.days_on_market_vs_median:.2f}
divergence_score: {div.divergence_score}

## Research
{research_block}

## Description (verbatim)
{listing.description or "(no description)"}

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
