"""prompt caching 的前缀装配。design.md §13。

**稳定前缀** = 用户偏好画像 + 评分 rubric + 该 suburb 的市场基线。
单套房源数据放其后，且**在最后一个 cache_control 断点之后**。

一批 20 套是 **20 次独立 API 调用共享同一个缓存前缀**（不是塞进一个 context）。
per-candidate 顺序循环天然符合：并行的首次调用会同时 miss，因为缓存要等
第一个响应开始流式返回才可读。
"""

from __future__ import annotations

from typing import Any

from bluebower_contracts import (
    CriterionKind,
    CriterionSet,
    MarketContext,
    SemanticCriterion,
    UserPreference,
    ValuationRubric,
)

MIN_CACHEABLE_TOKENS: dict[str, int] = {
    "claude-opus-5": 512,
    "claude-fable-5": 512,
    "claude-opus-4-8": 1024,
    "claude-sonnet-5": 1024,
    "claude-sonnet-4-6": 1024,
    "claude-opus-4-7": 2048,
    "claude-opus-4-6": 4096,
    "claude-haiku-4-5": 4096,
}
"""最小可缓存前缀，**按模型而异且并不随代次单调**。

低于这个长度时前缀**静默不缓存** —— 不报错，`cache_creation_input_tokens` 直接是 0。

⚠️ 这张表存在的直接原因是一次误报：告警把阈值写死成 1024，于是每次 Triage 调用
（Haiku 4.5，前缀 1200–1600 token）都触发「prefix polluted」。但 Haiku 4.5 的最小值
是 **4096**，那个前缀本来就不可能被缓存 —— 告警报的是一个不存在的问题，而这种噪音
会让真正的前缀污染被淹没。

同一批候选里 Opus 5 的 valuation 前缀（约 4000 token）缓存命中良好，
可见问题从来不在缓存本身，而在告警的判据。
"""

DEFAULT_MIN_CACHEABLE = 4096
"""未知模型按最保守值处理 —— 宁可漏报也不要制造噪音告警。"""


def min_cacheable_tokens(model: str) -> int:
    """按模型前缀匹配 —— 模型 ID 可能带日期后缀（`claude-haiku-4-5-20251001`）。"""
    for name, minimum in MIN_CACHEABLE_TOKENS.items():
        if model.startswith(name):
            return minimum
    return DEFAULT_MIN_CACHEABLE


CACHE_TTL_1H: dict[str, Any] = {"type": "ephemeral", "ttl": "1h"}
"""不用默认的 5 分钟：单个候选若触发 Research 可能耗时数分钟，20 个候选跑下来
默认 TTL 会过期。1h 写入成本 2 倍、读取仍 0.1 倍，20 次读取下来明显划算。

Opus 5 的最小可缓存前缀是 512 token（Opus 4.8 为 1024），本前缀远超此值。
"""

CACHE_TTL_5M: dict[str, Any] = {"type": "ephemeral"}
"""默认 TTL。用在**同一次 agentic loop 内跨轮次**的滚动断点上。

与 1h 的取舍完全相反，因为复用的时间尺度不同：工具循环的相邻两轮只隔几秒到几十秒，
5 分钟绰绰有余，而写入只要 1.25 倍而不是 2 倍。1h 那 2 倍写入要靠 20 次读取摊平，
一个只跑三四轮的循环摊不平。

两次读取即回本（1.25 + 0.1 < 2），所以哪怕循环只跑两轮也不亏。
"""


def build_valuation_system(
    preference: UserPreference,
    rubric: ValuationRubric,
    market: MarketContext | None,
    criteria: CriterionSet | None = None,
) -> list[dict[str, Any]]:
    """稳定前缀在前，`cache_control` 打在**最后一个稳定块**上。

    ⚠️ 禁止在此函数内引入任何随请求变化的东西 —— 时间戳、UUID、run_id。
    一个字节的变化会让整个前缀之后的缓存全部失效，而症状是静默的
    （`cache_read_input_tokens` 变 0，见 anthropic_client 的告警）。

    **准则集放在前缀里是刻意的。** 它随版本变化，改一条准则会让整批缓存失效 ——
    但那正是应该发生的事：准则变了，所有房源本来就要重评（§5.1 触发条件）。
    换句话说，缓存的失效边界与重评的触发边界重合，这不是巧合而是同一个语义。
    反过来把它放进 user 消息倒会让每次调用都带着完整准则定义，既贵又缓存不了。

    ## 两个断点，因为这四块**不是同一个变化频率**

        画像 / rubric / 准则集      跟着**人**变 —— 一批候选里逐字相同
        suburb 基线                 跟着**房子在哪**变 —— 一批里会变好几次

    只打一个断点（原来的写法）时，缓存条目覆盖的是「tools + 块 1–4」这一整段。
    于是 suburb 一换，块 4 的文本变了，**整条查不中** —— 前面三块明明一个字没动，
    也跟着 miss。

    而 `sort_for_dispatch` 按 lane → 陈旧时长排序，**不按 suburb 分组**（那是对的，
    调度优先级不该为缓存让路）。实测评过分的十套横跨六个 suburb，也就是说前缀
    在一批里被反复打断。

    加上断点一之后，查找按「最长匹配的前缀」走：suburb 换了，块 1–3 仍然命中，
    只有块 4 需要重写。**用调度顺序去凑缓存是把两件不相干的事耦合起来；
    多一个断点则不依赖任何顺序。**

    ⚠️ 代价要实测，不要假设：多一个断点意味着多一个缓存条目。接上数据库之后
    比对前后的 `bluebower.usage.cache_read_input_tokens` 与
    `cache_creation_input_tokens` 才知道净收益 —— 这个仓库里所有关于成本的说法
    都该是量出来的。
    """
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": _preference_profile(preference)},
        {"type": "text", "text": _rubric_block(rubric)},
    ]
    if criteria is not None:
        blocks.append({"type": "text", "text": _criteria_block(criteria)})

    # ── 断点一：跟着**人**走的那一段到此为止 ──────────────────────
    # 这三块（画像 / rubric / 准则集）只在用户改了偏好或准则时变；一批候选里
    # 逐字相同。断点打在这里，是为了让它们在**跨 suburb 时仍然命中** —— 见
    # 下面那一段。
    blocks[-1]["cache_control"] = CACHE_TTL_1H

    blocks.append(
        {
            "type": "text",
            "text": _market_baseline(market),
            # ── 断点二：跟着 **suburb** 走的那一段 ──────────────
            # 渲染顺序是 tools → system → messages，所以这个断点把
            # tools + 全部 system 块一起缓存了。同 suburb 的下一套房源命中它。
            "cache_control": CACHE_TTL_1H,
        }
    )
    return blocks


def _criteria_block(criteria: CriterionSet) -> str:
    """告诉模型准则是什么、哪些归它判、以及**分数不归它算**。

    确定性准则也要列出来（带权重）：模型写 `fit_rationale` 时需要知道这套房子
    在土地、通勤、学区上各是什么情况，否则它只能就着描述空谈。但它们的判定结果
    是随房源变化的，所以只在这里放**定义**，判定放 user 消息。
    """
    lines: list[str] = [f"# Scoring criteria (criteria version v{criteria.version})"]
    lines.append(
        "fit_score is computed in code as a weighted sum of these criteria. "
        "**You do not produce fit_score.** Your job is to judge the semantic "
        "criteria below and to explain what the combined verdicts mean.\n"
    )

    code_judged = [c for c in criteria.criteria if c.kind is not CriterionKind.SEMANTIC]
    if code_judged:
        lines.append("## Resolved in code (verdicts arrive with each listing)")
        for c in code_judged:
            veto = "  [veto — handled by the hard filter]" if c.veto else ""
            lines.append(f"- {c.key} (weight {c.weight:.2f}): {c.label}{veto}")
        lines.append("")

    semantic = [c for c in criteria.criteria if isinstance(c, SemanticCriterion)]
    if semantic:
        lines.append("## Yours to judge — one verdict each, no scores")
        for c in semantic:
            lines.append(f"- {c.key} (weight {c.weight:.2f}): {c.description}")
        lines.append(
            "\nReturn `satisfied`, `unsatisfied`, or `unknown` for every one of "
            "them. **`unknown` when the description does not say** — that is a "
            "real answer, and a criterion nobody can judge is dropped from the "
            "weighting rather than scored as zero. Guessing corrupts the score "
            "in a way nothing downstream can detect.\n"
        )
    return "\n".join(lines)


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


def _market_baseline(m: MarketContext | None) -> str:
    """`None` = 这一轮没有政府基线（`no_market_baseline` 消融臂，或新 suburb）。

    **明确写出「没有」而不是省略这一块**：省略的话模型不知道自己缺了什么，
    会拿要价当成唯一锚点去推断「这个价合不合理」，而那正是这一臂要测的
    能力差。写清楚它才知道该降低置信度。
    """
    if m is None:
        return (
            "# Market baseline\n"
            "No government median is available for this suburb and property type in "
            "this run. You have the asking price and the research findings only — "
            "say so in value_rationale and lower your confidence accordingly.\n"
        )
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
