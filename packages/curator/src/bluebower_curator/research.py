"""Research Agent。design.md §3.3。

**这里是本系统 agent 属性最实在的体现**：深度由信号冲突程度决定，而
**终止条件真正归模型所有** —— 当它判断已能解释 divergence、或继续检索
不会带来新信息时结束。这是它区别于「固定 enrichment 步骤」的关键。

护栏（§3.3）：工具调用上限、墙钟超时 ⇒ 降级返回部分数据 + 低置信度标记，
候选转 `SCORED_DEGRADED`（§3.1.2）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from bluebower_contracts import (
    CandidateState,
    Finding,
    ResearchReport,
    require_divergence,
)
from bluebower_telemetry import ROUTES, InstrumentedAnthropic, node_span

log = logging.getLogger(__name__)

WALL_CLOCK_TIMEOUT_S = 180.0
"""单房源墙钟超时。checkpoint 的 48h TTL 是这个数的约 1000 倍余量。"""

_SYSTEM = """You are investigating a Melbourne property listing. Your goal is to
**explain or refute an already-quantified contradiction**.

The contradiction has been computed by deterministic code and handed to you — do
not recompute it. Your task is to find out what causes it.

## When to stop
Once you can explain the contradiction, or you judge that further searching will
not yield new information, **stop and output your conclusion**.
Do not make extra tool calls to look diligent; and do not manufacture a
conclusion when the evidence is thin — in that case write the open questions
into unresolved_questions.

## Output requirements
Every finding must carry a source (URL or tool name) — do not write claims you
cannot trace.
premium_attribution: only explanations for the premium that you **have evidence
for**.
red_flags: the substantive risks you found (fronting a main road, heritage
overlay, planned development nearby, hints of structural problems).
confidence reflects how sufficient the evidence is, not how assertive you sound.
"""


_SYSTEM_FIXED_DEPTH = """You are investigating a Melbourne property listing by working
through a fixed checklist. This is the control arm of an ablation: the depth of the
investigation is prescribed here rather than left to your judgement.

Do all four of these, in order, for every listing — including when the answer seems
obvious after the first one:

1. `get_suburb_medians` for this suburb and property type
2. `get_school_zones` for the address
3. `get_planning_data` for the address
4. `get_transport_access` for the address

Then write your conclusion. **Do not stop early** because the picture already looks
clear, and do not add further searching beyond the checklist.

## Output requirements
Every finding must carry a source (URL or tool name) — do not write claims you
cannot trace. premium_attribution: only explanations you have evidence for.
red_flags: the substantive risks you found. confidence reflects how sufficient the
evidence is, not how assertive you sound.
"""
"""固定深度那一臂的 prompt。design.md §7 第三组对照。

与 `_SYSTEM` 的差别**只有终止条件**：那份把「什么时候够了」交给模型（这是本系统
agent 属性最实在的地方），这份写死成四步清单。其余（可追溯的来源、置信度的含义）
逐字保持一致 —— 否则测出来的差异里混进了 prompt 措辞的影响，而那不是要测的变量。
"""


def _user_prompt(state: CandidateState) -> str:
    listing = state["listing"]
    div = require_divergence(state)
    triage = state.get("triage")
    focus = ", ".join(triage.focus_areas) if triage else "(no particular direction)"

    return f"""## The contradiction to explain
Asking vs suburb median for this property type: {div.median_delta_text}
Suburb trend: {div.trend_direction}
Days on market / suburb median: {div.days_on_market_vs_median:.2f}
divergence_score: {div.divergence_score}

## Focus areas from triage
{focus}
Triage reasoning: {triage.reason if triage else "—"}

## Listing
{listing.address}, {listing.suburb}
{listing.beds} bed, {listing.baths} bath; type {listing.property_type}; land {listing.land_size_sqm or "not listed"} sqm
Asking: {f"AUD {listing.asking_price:,}" if listing.asking_price else listing.price_guide_text or "no price listed"}

## Description (verbatim)
{listing.description or "(no description)"}
"""


@node_span("research")
async def research_node(
    state: CandidateState,
    *,
    client: InstrumentedAnthropic,
    tools: list[Any],
    fixed_depth: bool = False,
) -> CandidateState:
    """`fixed_depth=True` 换成清单式 prompt —— §7 第三组对照的实验臂。

    默认 False，也就是说主流水线的行为一个字节都没变。消融臂由装配层
    （`build_graph`）按 `Ablation` 显式打开。
    """
    listing_id = state["listing_id"]
    rounds = state.get("research_rounds", 0)

    try:
        message = await asyncio.wait_for(
            client.run_tools(
                route=ROUTES["research"],
                tools=tools,
                system=_SYSTEM_FIXED_DEPTH if fixed_depth else _SYSTEM,
                messages=[{"role": "user", "content": _user_prompt(state)}],
                span_name="llm.research",
            ),
            timeout=WALL_CLOCK_TIMEOUT_S,
        )
    except TimeoutError:
        # 降级而非失败：返回部分数据 + 低置信度 ⇒ 候选转 SCORED_DEGRADED
        log.warning("research wall-clock timeout listing=%s", listing_id)
        return {  # type: ignore[return-value]
            "research": ResearchReport(
                listing_id=listing_id,
                confidence="low",
                unresolved_questions=["Research timed out before completing."],
                degraded=True,
            ),
            "research_rounds": rounds + 1,
        }

    return {  # type: ignore[return-value]
        "research": _to_report(listing_id, message),
        "research_rounds": rounds + 1,
    }


def _to_report(listing_id: str, message: Any) -> ResearchReport:
    """tool_runner 的最终 message → 类型化契约。

    这里用第二次轻量调用做结构化提取会更稳，但会加一次成本；
    先尝试直接解析模型输出的 JSON 块，失败则把全文塞进单条 finding。
    """
    text = "".join(
        block.text for block in message.content if getattr(block, "type", None) == "text"
    )
    try:
        payload = json.loads(text[text.index("{") : text.rindex("}") + 1])
        return ResearchReport.model_validate({**payload, "listing_id": listing_id})
    except (ValueError, KeyError):
        return ResearchReport(
            listing_id=listing_id,
            findings=[Finding(claim=text[:2000], source="research_agent", confidence="medium")],
            confidence="medium",
        )
