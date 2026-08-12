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

_SYSTEM = """你在调查一套墨尔本房源，目标是**解释或推翻一个已量化的矛盾**。

矛盾已由确定性代码算出并给你 —— 不要重算。你的任务是找出它的原因。

## 何时停止
当你能解释这个矛盾，或判断继续检索不会带来新信息时，**就停下来输出结论**。
不要为了看起来勤奋而多调工具；也不要在证据不足时假装有结论 ——
那种情况把疑问写进 unresolved_questions。

## 输出要求
每条 finding 必须带 source（URL 或工具名）—— 无法溯源的论断不要写。
premium_attribution 只写你**有证据支持**的溢价解释。
red_flags 写你发现的实质风险（临主干道、遗产限制、规划中的开发、结构问题暗示）。
confidence 反映证据的充分程度，不是你的语气。
"""


def _user_prompt(state: CandidateState) -> str:
    listing = state["listing"]
    div = require_divergence(state)
    triage = state.get("triage")
    focus = ", ".join(triage.focus_areas) if triage else "（无特定方向）"

    return f"""## 要解释的矛盾
要价 vs 区域同户型中位价：{div.asking_vs_median_pct:+.1f}%
区域趋势：{div.trend_direction}
挂牌天数 / 区域中位：{div.days_on_market_vs_median:.2f}
divergence_score：{div.divergence_score}

## 分诊给出的关注方向
{focus}
分诊理由：{triage.reason if triage else "—"}

## 房源
{listing.address}，{listing.suburb}
{listing.beds} 卧 {listing.baths} 卫，类型 {listing.property_type}，土地 {listing.land_size_sqm or "未列出"} sqm
要价：{f"AUD {listing.asking_price:,}" if listing.asking_price else listing.price_guide_text or "未标价"}

## 描述原文
{listing.description or "（无描述）"}
"""


@node_span("research")
async def research_node(
    state: CandidateState,
    *,
    client: InstrumentedAnthropic,
    tools: list[Any],
) -> CandidateState:
    listing_id = state["listing_id"]
    rounds = state.get("research_rounds", 0)

    try:
        message = await asyncio.wait_for(
            client.run_tools(
                route=ROUTES["research"],
                tools=tools,
                system=_SYSTEM,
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
                unresolved_questions=["调研超时，未完成"],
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
