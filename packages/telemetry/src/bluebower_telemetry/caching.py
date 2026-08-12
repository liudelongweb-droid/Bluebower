"""prompt caching 的前缀装配。design.md §13。

**稳定前缀** = 用户偏好画像 + 评分 rubric + 该 suburb 的市场基线。
单套房源数据放其后，且**在最后一个 cache_control 断点之后**。

一批 20 套是 **20 次独立 API 调用共享同一个缓存前缀**（不是塞进一个 context）。
per-candidate 顺序循环天然符合：并行的首次调用会同时 miss，因为缓存要等
第一个响应开始流式返回才可读。
"""

from __future__ import annotations

from typing import Any

from bluebower_contracts import MarketContext, UserPreference, ValuationRubric

CACHE_TTL_1H: dict[str, Any] = {"type": "ephemeral", "ttl": "1h"}
"""不用默认的 5 分钟：单个候选若触发 Research 可能耗时数分钟，20 个候选跑下来
默认 TTL 会过期。1h 写入成本 2 倍、读取仍 0.1 倍，20 次读取下来明显划算。

Opus 5 的最小可缓存前缀是 512 token（Opus 4.8 为 1024），本前缀远超此值。
"""


def build_valuation_system(
    preference: UserPreference,
    rubric: ValuationRubric,
    market: MarketContext,
) -> list[dict[str, Any]]:
    """稳定前缀在前，`cache_control` 打在**最后一个稳定块**上。

    ⚠️ 禁止在此函数内引入任何随请求变化的东西 —— 时间戳、UUID、run_id。
    一个字节的变化会让整个前缀之后的缓存全部失效，而症状是静默的
    （`cache_read_input_tokens` 变 0，见 anthropic_client 的告警）。
    """
    return [
        {
            "type": "text",
            "text": _preference_profile(preference),
        },
        {
            "type": "text",
            "text": _rubric_block(rubric),
        },
        {
            "type": "text",
            "text": _market_baseline(market),
            # 断点打在最后 —— tools → system → messages 的渲染顺序意味着
            # 这一个断点把 tools + 全部 system 块一起缓存了
            "cache_control": CACHE_TTL_1H,
        },
    ]


def _preference_profile(p: UserPreference) -> str:
    return (
        f"# 买家画像（偏好版本 v{p.version}）\n"
        f"预算：AUD {p.budget_min or 0:,}–{p.budget_max:,}\n"
        f"最少 {p.min_beds} 卧 / {p.min_baths} 卫\n"
        f"房型：{', '.join(p.property_types)}\n"
        f"目标区域：{', '.join(p.target_suburbs)}\n"
        f"权重：{p.weights}\n"
        f"负向约束（命中即扣分并列入 red_flags）：{', '.join(p.negative_constraints) or '无'}\n"
    )


def _rubric_block(r: ValuationRubric) -> str:
    anchors = "\n".join(f"  {score} 分 = {desc}" for score, desc in sorted(r.anchors.items()))
    return (
        f"# 评分 rubric（version {r.version_hash}）\n"
        f"{r.prompt}\n\n"
        f"## 分数锚点 —— 评分必须是绝对的，不是与本批其他房源相对的\n{anchors}\n\n"
        "同一套房源在不同批次、不同轮次评出的分数必须可比：去重规则依赖"
        "「分数较上次通知提高 +10」，且库中并存来自十几个批次的分数并被一起排序。\n"
    )


def _market_baseline(m: MarketContext) -> str:
    avm = (
        f"Domain AVM 估价：AUD {m.domain_avm_estimate:,}\n"
        if m.domain_avm_estimate is not None
        else "Domain AVM：不可得（该 package 未启用）—— 依赖政府基线与调研发现作为对照源\n"
    )
    return (
        f"# {m.suburb} 市场基线（{m.property_type}）\n"
        f"维州政府同区同户型中位价：AUD {m.vic_median_price:,}\n"
        f"近四季度趋势：{m.vic_median_trend_4q:+.1%}\n"
        f"{avm}"
        f"基线发布时间：{m.baseline_published_at:%Y-%m-%d}\n"
    )
