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
        f"# Buyer profile (preference version v{p.version})\n"
        f"Budget: AUD {p.budget_min or 0:,}–{p.budget_max:,}\n"
        f"At least {p.min_beds} bed / {p.min_baths} bath\n"
        f"Property types: {', '.join(p.property_types)}\n"
        f"Target suburbs: {', '.join(p.target_suburbs)}\n"
        f"Weights: {p.weights}\n"
        f"Negative constraints (each one hit costs points and goes into "
        f"red_flags): {', '.join(p.negative_constraints) or 'none'}\n"
    )


def _rubric_block(r: ValuationRubric) -> str:
    anchors = "\n".join(f"  {score} = {desc}" for score, desc in sorted(r.anchors.items()))
    return (
        f"# Scoring rubric (version {r.version_hash})\n"
        f"{r.prompt}\n\n"
        "## Score anchors — scoring must be absolute, never relative to the "
        f"other listings in this batch\n{anchors}\n\n"
        "Scores for the same listing across different batches and different runs "
        'must be comparable: the dedup rule depends on "score is +10 above the '
        'last notification", and scores from a dozen batches coexist in the '
        "database and get ranked together.\n"
    )


def _market_baseline(m: MarketContext) -> str:
    avm = (
        f"Domain AVM estimate: AUD {m.domain_avm_estimate:,}\n"
        if m.domain_avm_estimate is not None
        else "Domain AVM: unavailable (package not enabled) — rely on the "
        "government baseline and the research findings as the comparison source\n"
    )
    return (
        f"# {m.suburb} market baseline ({m.property_type})\n"
        f"Victorian government median for this suburb and property type: "
        f"AUD {m.vic_median_price:,}\n"
        f"Trend over the last four quarters: {m.vic_median_trend_4q:+.1%}\n"
        f"{avm}"
        f"Baseline published: {m.baseline_published_at:%Y-%m-%d}\n"
    )
