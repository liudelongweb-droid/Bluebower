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

_SYSTEM = """你在为一个墨尔本买房者做房源分诊。

给你的数值信号**已由代码算好**——不要重新计算或质疑它们，直接使用。
你的任务是判断：**这套房源里有没有数值信号解释不了的东西？**

触发调研（needs_research=true）的典型情形：
- 描述里出现暗示特殊情况的措辞：deceased estate、sold as is、mortgagee in
  possession、renovator's delight、development potential STCA、under instructions
- 要价与区域中位价严重偏离，且描述里找不到明显理由
- 描述刻意含糊、回避关键信息（未提朝向/未提土地/未提年代）

**不要**触发调研的典型情形：
- 偏离能被房源属性直接解释（大宅落在公寓为主的区、地块远大于中位）
- 各项数值都在正常范围且描述平实完整

另外输出两个字段供检索层使用：
- feature_tags：中性特征标签，**剥掉一切营销词汇**。
  写 "north facing"、"period features"、"main road frontage"、"renovator"，
  不写 "stunning"、"sought-after"、"entertainer's delight"
- neutral_summary：一到两句中性描述，只保留可核查的事实
"""


def _user_prompt(state: CandidateState, pref: UserPreference) -> str:
    listing = state["listing"]
    div = require_divergence(state)
    market = state["market"]

    avm_line = (
        f"要价 vs Domain AVM：{div.asking_vs_avm_pct:+.1f}%"
        if div.asking_vs_avm_pct is not None
        else "Domain AVM：不可得"
    )
    return f"""## 数值信号（代码算好，直接用）
要价 vs {listing.suburb} 同户型中位价（AUD {market.vic_median_price:,}）：{div.asking_vs_median_pct:+.1f}%
{avm_line}
区域四季度趋势：{div.trend_direction}（{market.vic_median_trend_4q:+.1%}）
挂牌天数 / 区域中位：{div.days_on_market_vs_median:.2f}
divergence_score：{div.divergence_score}

## 房源
{listing.address}，{listing.beds} 卧 {listing.baths} 卫 {listing.carspaces} 车位
类型：{listing.property_type}，土地：{listing.land_size_sqm or "未列出"} sqm
要价：{f"AUD {listing.asking_price:,}" if listing.asking_price else listing.price_guide_text or "未标价"}

## 描述原文
{listing.description or "（无描述）"}

## 买家偏好摘要
预算 AUD {pref.budget_min or 0:,}–{pref.budget_max:,}；负向约束：{", ".join(pref.negative_constraints) or "无"}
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
