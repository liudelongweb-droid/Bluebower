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

import logging
from typing import Any

from bluebower_contracts import (
    CandidateState,
    CriterionAssessment,
    CriterionKind,
    CriterionSet,
    UserPreference,
    ValuationJudgement,
    ValuationResult,
    ValuationRubric,
    Verdict,
    aggregate_fit,
    require_divergence,
)
from bluebower_telemetry import ROUTES, InstrumentedAnthropic, build_valuation_system, node_span

log = logging.getLogger(__name__)

_TASK = """Judge the semantic criteria, then explain the fit and price the listing.

## semantic_verdicts — one per semantic criterion, no scores
`satisfied`, `unsatisfied`, or `unknown`. **`unknown` when the description does
not say.** A criterion nobody can judge leaves the weighting entirely; a guess
becomes a number that nothing downstream can question.

## fit_rationale — what the verdicts add up to
fit_score is computed in code from the criterion verdicts and their weights, so
**do not state a fit number and do not argue for one**. Explain what the
combination means for this buyer: which criteria carry it, which drag it, and
whether anything unresolved would change the picture.

## value_score (0–100) — how good the price is against market evidence
This one is yours. Judge against the suburb sales baseline and trend, using the
research findings to explain or refute the apparent deviation. It stays separate
from fit: a property can be "great value but an indifferent layout", or "a
perfect match but overpriced" — two different notifications, two different
responses.

## value_score must be absolute, never relative to the other listings in this batch
Scores for the same property across different batches and different runs have to
be comparable (the dedup rule depends on "+10 above last time", and scores from a
dozen batches coexist in the database and get ranked together). Score strictly
against the rubric anchors.

## Both rationales are rejected if they do not name evidence
They are stored and shown to the buyer, so a rationale has to say what you
concluded and what you concluded it from. "placeholder", "n/a", "good value" and
anything else that would read the same for any property is rejected outright and
sent back to you. A score at the very bottom or top of the range needs the most
specific justification, not the least — that is the strongest claim available.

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

## Criterion verdicts resolved in code
{_assessment_block(state)}

## What this buyer said about similar listings
{feedback_block(state)}

## Description (verbatim)
{listing.description or "(no description)"}

{_TASK}
"""


def feedback_block(state: CandidateState) -> str:
    """这个人对**很像的房子**写过什么（§5.6）。检索在图外面做完，这里只负责摆出来。

    公开（没有前导下划线）是为了能单独测：这三种状态在 prompt 里说的是三句不同的
    话，而说错了的后果是整张消融表归因不了 —— 那值得一条测试钉住。

    ## 三种状态必须说得不一样

        键不存在    `no_feedback_history` 那一臂 —— 这次刻意不检索
        空列表      检索了，没有相似的旧反馈（新用户，或都不像）
        有几条      带着相似度一起给

    前两种在 prompt 里写成同一句话，消融表就废了：一臂的差异会被解释成
    「这个人恰好没有历史反馈」。

    ## 相似度要一起给

    基线是词面重合（见 `bluebower_contracts.history`），而中介文案套话极多 ——
    实测分数普遍在 0.006–0.03 之间，排名近乎平的。把这个数摆给模型，并明说它
    是弱信号，比让它以为「这是系统挑出来的最相似的一套」要诚实得多。
    """
    if "feedback_echo" not in state:
        return "(Not retrieved for this run — this is the no_feedback_history arm.)"
    echoes = state.get("feedback_echo") or []
    if not echoes:
        return "(Nothing retrieved — no earlier note of theirs resembles this listing.)"

    lines = "\n".join(
        f"- {e.address}: they {e.verdict.value} it — “{e.reason}” (text overlap {e.similarity:.3f})"
        for e in echoes
    )
    return f"""These are the buyer's own words about listings whose copy resembles this
one. **Text overlap is a weak match** — agents reuse the same phrases, so a low
number means little more than "both are house listings". Treat a note as relevant
only when it is about something this listing actually has, and say so in the
rationale when it changes your reading. Never treat it as a verdict on this
listing.
{lines}"""


def _assessment_block(state: CandidateState) -> str:
    """把确定性判定摆给模型看 —— 它写 `fit_rationale` 需要知道这套房子在土地、
    通勤、学区上各是什么情况，否则只能就着描述空谈。

    **连同 evidence 一起给**：「commute satisfied」远不如「19 min from Olympic
    Blvd by driving at 20:00」有用，后者才让模型能写出具体的理由。
    """
    assessments = state.get("assessments") or []
    if not assessments:
        return "(none — criteria are not configured for this run)"
    return "\n".join(
        f"- {a.criterion_key}: {a.verdict.value}"
        f"{f' ({a.score:.2f})' if a.score is not None else ''} — {a.evidence}"
        for a in assessments
    )


MIN_COVERED_FOR_CONFIDENCE = 0.7
"""覆盖率低于此值时把 confidence 压到 low，无论模型说什么。

分数本身仍然有效（判得出来的那部分算得没错），但它建立在不到七成的准则上 ——
那是证据不足，不是判断可靠。模型看不到覆盖率，所以这个降级必须由代码做。
"""


def _merge_semantic(
    state: CandidateState, judgement: ValuationJudgement, criteria: CriterionSet
) -> list[CriterionAssessment]:
    """确定性判定 + 模型的 semantic 判定 = 完整判定集。

    **模型漏答的 semantic 准则补成 `UNKNOWN`，而不是让它消失。** 消失会让
    `aggregate_fit` 把那条准则当作「不存在」，它的权重从分母里静默蒸发；补成
    UNKNOWN 则如实记为「判不了」，同样退出分母但会出现在 `unknown_keys` 里 ——
    差别在于后者看得见。
    """
    merged = [a for a in (state.get("assessments") or []) if a.verdict is not Verdict.UNKNOWN]
    resolved = {a.criterion_key for a in merged}

    by_key = {v.criterion_key: v for v in judgement.semantic_verdicts}
    for criterion in criteria.criteria:
        if criterion.kind is not CriterionKind.SEMANTIC or criterion.key in resolved:
            continue
        verdict = by_key.get(criterion.key)
        if verdict is None:
            merged.append(
                CriterionAssessment(
                    criterion_key=criterion.key,
                    verdict=Verdict.UNKNOWN,
                    evidence="model returned no verdict for this criterion",
                )
            )
            continue
        merged.append(
            CriterionAssessment(
                criterion_key=criterion.key,
                verdict=verdict.verdict,
                # semantic 判定是二值的：满足即满分，不满足即零分。中间态由
                # `UNKNOWN` 承载，而不是由模型给一个它算不准的小数。
                score=None
                if verdict.verdict is Verdict.UNKNOWN
                else (1.0 if verdict.verdict is Verdict.SATISFIED else 0.0),
                evidence=verdict.evidence,
            )
        )

    # 未被模型覆盖、也不是 semantic 的 UNKNOWN（例如没接路由）要保留下来 ——
    # 它们是覆盖率缺口的真实来源。
    known = {a.criterion_key for a in merged}
    merged.extend(a for a in (state.get("assessments") or []) if a.criterion_key not in known)
    return merged


@node_span("valuation")
async def valuation_node(
    state: CandidateState,
    *,
    client: InstrumentedAnthropic,
    preference: UserPreference,
    rubric: ValuationRubric,
    criteria: CriterionSet | None = None,
    comparisons: list[Any] | None = None,
) -> CandidateState:
    # 稳定前缀（偏好画像 + rubric + 准则集 + suburb 基线）打 cache_control，
    # 单套房源数据放其后 —— 一批 20 套是 20 次调用共享同一前缀（§13）
    system = build_valuation_system(preference, rubric, state["market"], criteria)

    judgement = await client.parse(
        route=ROUTES["valuation"],
        output_format=ValuationJudgement,
        system=system,
        messages=[{"role": "user", "content": _user_prompt(state)}],
        span_name="llm.valuation",
    )

    assessments = _merge_semantic(state, judgement, criteria) if criteria else []
    fit = aggregate_fit(assessments, criteria.scoring_weights()) if criteria else None

    rationale = judgement.fit_rationale
    confidence = judgement.confidence
    if fit is None or fit.value is None:
        # 一条准则都判不出来。给 0 分是编造，但契约要求一个数 —— 所以把这件事
        # 写进 rationale 并强制低置信度，让它在看板上无法被误读成「这房子很差」。
        log.warning("%s: 没有任何准则可判，fit_score 无意义", state["listing_id"])
        fit_score = 0.0
        confidence = "low"
        rationale = f"No criterion could be judged for this listing. {rationale}"
    else:
        fit_score = fit.value
        if fit.covered_weight < MIN_COVERED_FOR_CONFIDENCE:
            confidence = "low"
            rationale = (
                f"Based on {fit.covered_weight:.0%} of the criteria by weight "
                f"({', '.join(fit.unknown_keys)} could not be judged). {rationale}"
            )

    result = ValuationResult(
        # listing_id 由代码回填 —— 不信任模型复述标识符
        listing_id=state["listing_id"],
        fit_score=fit_score,
        value_score=judgement.value_score,
        fit_rationale=rationale,
        value_rationale=judgement.value_rationale,
        red_flags=judgement.red_flags,
        comparisons=comparisons or [],
        needs_more_research=judgement.needs_more_research,
        confidence=confidence,
    )
    return {"result": result, "assessments": assessments}  # type: ignore[return-value]
