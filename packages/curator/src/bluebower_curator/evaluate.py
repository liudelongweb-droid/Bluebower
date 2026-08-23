"""准则判定器 —— 把 `Criterion` 变成 `CriterionAssessment`。design.md §3.4 / §5。

**这里是「大多数准则不需要模型」那句话的实现。** `threshold` 完全由本模块算出；
`proximity` 与 `within_zone` 同样是确定性判定，只是各自等一个数据源接进来；
只有 `semantic` 走模型，且它也不打分，只给 verdict（见 `SemanticCriterion`）。

**未接入的判定必须诚实地返回 `UNKNOWN`，而不是猜一个值。**
这是 `aggregate_fit` 的归一化能成立的前提：判不了的准则退出分母，分数仍然可用，
`covered_weight` 同时告诉调用方这个分数建立在多少准则之上。如果这里为了「让分数
好看」随手给个 0.5，那条准则就永远不会被发现是坏的。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, assert_never

from bluebower_contracts import (
    Criterion,
    CriterionAssessment,
    CriterionKind,
    ProximityCriterion,
    SemanticCriterion,
    ThresholdCriterion,
    Verdict,
    WithinZoneCriterion,
    ZoneQualityCriterion,
)

log = logging.getLogger(__name__)


@dataclass(slots=True)
class DerivedFacts:
    """判定所需的、由采集层预先查好的派生事实。

    **curator 不依赖 collector。** 学区索引与路由客户端都住在采集层，本模块只接收
    它们的结果 —— 否则筛选层会因为「想判一条准则」而拖进 GeoJSON 解析和 HTTP 客户端。

    ⚠️ **`None` 与空值不是一回事，三值判定的全部意义就在这个区分上：**
    `school_zones is None` 表示这条从未被查过 → `UNKNOWN`；
    `school_zones == []` 表示查过了、这个坐标不落在任何学区内 → `UNSATISFIED`。
    把两者混为一谈，等于把「不知道」和「不满足」合并，而那正是 `Verdict` 要分开的。
    """

    school_zones: list[str] | None = None
    school_zone_year: str | None = None
    """边界年份。发布方声明学区仅适用于入学决策、且逐年重划，所以它必须进 evidence。"""

    travel_minutes: dict[str, float] = field(default_factory=dict[str, float])
    """`criterion_key` → 分钟。按准则分别存，因为多个 proximity 准则
    （公司、父母家）各有各的目的地与出发时间。缺 key 即未查。"""

    unresolved: dict[str, str] = field(default_factory=dict[str, str])
    """字段名 → **为什么它仍然缺**。补数据那几层查过之后留下的账。

    ⚠️ **只记原因，绝不填值。** 这一格存在的理由正是不让「补不到」变成「编一个」：
    模型被要求交出一个数字时一定交得出来，而编出来的 500 与真值长得一模一样，
    会一路进 fit 分、进 eval、进 golden set，没有任何一层会再看它一眼
    （见 `ListingGapFill.unresolved` 与 `Verdict.UNKNOWN` 的说明）。

    它改变的只有**证据文案**：从「这条房源没有这个字段」变成「查了地籍、也读了
    文案，都没有」—— 前者读起来像我们没查，后者说明这是关于这套房子的事实。
    """


def _fmt(value: float) -> str:
    """给人和模型看的数字格式。

    `:g` 会把 1925000 写成 `1.925e+06` —— 这串字符会进 prompt 与看板，科学计数法
    既难读，也让模型更容易在量级上出错。千位以上一律加分隔符。
    """
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:g}"


def _band_score(
    value: float, floor: float | None, ceiling: float | None, ideal: float | None
) -> float:
    """把数值映射到 [0, 1] 的满足度。

    **门槛之上仍然越好越加分** —— 土地 380 是底线，但 651 和 500 不该同分。
    `ideal` 是满分点，从它向可用边界线性衰减；没有 `ideal` 就退化成二值。

    三种形状（由哪一侧有边界决定，不需要额外的方向字段）：

        越大越好   floor=380  ideal=700          651 → 0.85
        越小越好   ideal=25   ceiling=40          32 → 0.53
        区间       floor .. ideal .. ceiling     两侧各自线性衰减

    边界与 ideal 重合时分母为零，此时该侧直接记满分 —— 那是「门槛即理想」，
    不是错误配置。
    """
    if ideal is None:
        return 1.0
    if value >= ideal:
        if ceiling is None or ceiling <= ideal:
            return 1.0
        return max(0.0, 1.0 - (value - ideal) / (ceiling - ideal))
    if floor is None or floor >= ideal:
        return 1.0
    return max(0.0, (value - floor) / (ideal - floor))


def evaluate_threshold(
    criterion: ThresholdCriterion,
    listing: dict[str, Any],
    facts: DerivedFacts | None = None,
) -> CriterionAssessment:
    """数值阈值。字段缺失 → `UNKNOWN`，**不是 0 分**。

    缺失与不满足是两件不同的事：57 Relowe Crescent 在 REA 上没有土地面积，
    那不代表它的地小。把缺失当 0 会让数据不全的房源被系统性淘汰，而数据全不全
    取决于中介录入习惯。

    缺失时的证据取自 `facts.unresolved` —— **补数据那几层查过什么、结果如何**。
    「查了地籍、也读了文案，都没有」与「这条房源没有这个字段」在判定上相同，
    但在人读起来完全不同：后者像是我们没查。
    """
    raw = listing.get(criterion.field)
    if raw is None:
        why = (facts.unresolved.get(criterion.field) if facts else None) or (
            f"{criterion.field} is not available for this listing"
        )
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.UNKNOWN,
            evidence=why,
        )
    value = float(raw)

    if criterion.floor is not None and value < criterion.floor:
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.UNSATISFIED,
            score=0.0,
            evidence=f"{criterion.field} {_fmt(value)} is below the {_fmt(criterion.floor)} floor",
        )
    if criterion.ceiling is not None and value > criterion.ceiling:
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.UNSATISFIED,
            score=0.0,
            evidence=f"{criterion.field} {_fmt(value)} exceeds the {_fmt(criterion.ceiling)} ceiling",
        )

    score = _band_score(value, criterion.floor, criterion.ceiling, criterion.ideal)
    if criterion.ideal is None:
        detail = "within the accepted range"
    elif score >= 1.0:
        detail = f"at or better than the {_fmt(criterion.ideal)} ideal"
    elif value > criterion.ideal:
        # ⚠️ 措辞必须跟着方向走。价格越小越好，1,925,000 相对 1,600,000 的理想值是
        # **超出**而不是「不足」—— 写成 "short of" 会让读这段 evidence 的模型
        # 把扣分理由解释反。
        detail = f"above the {_fmt(criterion.ideal)} ideal"
    else:
        detail = f"short of the {_fmt(criterion.ideal)} ideal"
    return CriterionAssessment(
        criterion_key=criterion.key,
        verdict=Verdict.SATISFIED,
        score=round(score, 4),
        evidence=f"{criterion.field} {_fmt(value)}, {detail}",
    )


def evaluate_within_zone(
    criterion: WithinZoneCriterion, facts: DerivedFacts
) -> CriterionAssessment:
    """点是否落在指定学区内。**二值** —— 「在不在某个学区里」没有中间态。

    不在目标学区时 evidence 要说出**实际落在哪个学区**：「不在 Balwyn High 学区」
    是没用的信息，「在 Koonung Secondary College 学区」才让人能判断这个扣分是否
    可接受。
    """
    if facts.school_zones is None:
        return _pending(criterion, f"zone dataset {criterion.dataset!r} is not loaded yet")

    boundary = f" ({facts.school_zone_year} boundary)" if facts.school_zone_year else ""
    matched = [name for name in facts.school_zones if name in criterion.zone_names]
    if matched:
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.SATISFIED,
            score=1.0,
            evidence=f"falls within {matched[0]}{boundary}",
        )
    actual = ", ".join(facts.school_zones) if facts.school_zones else "no zone"
    return CriterionAssessment(
        criterion_key=criterion.key,
        verdict=Verdict.UNSATISFIED,
        score=0.0,
        evidence=f"falls within {actual}{boundary}, not {' / '.join(criterion.zone_names)}",
    )


def evaluate_zone_quality(
    criterion: ZoneQualityCriterion, facts: DerivedFacts
) -> CriterionAssessment:
    """落在哪个学区 + 那个学校有多好。**四态，不是二态。**

    这条准则存在的全部意义在于区分中间两行 —— 而它们都长得像「没拿到分」：

        school_zones is None    没查过                 UNKNOWN
        school_zones == []      查了，不在任何学区内     UNSATISFIED（这是事实，不是缺数据）
        在学区内，但表里没有     没有这所学校的数据       UNKNOWN（默认）或 unlisted_score
        在学区内，表里有         查表得分                SATISFIED

    第 2 行与第 3 行合并是最容易犯的错：前者是关于**房子**的事实（它确实不在任何
    学区里），后者是关于**我们**的事实（这张表没覆盖到）。把后者也判成 0 分，
    等于让评分表的覆盖范围去决定房源的好坏，而覆盖范围只反映编表人的精力。

    落在多个学区时取**最高分**：多学区通常是边界重叠或不同年级层，买家能选好的
    那所，按最差的算会低估这套房子。
    """
    if facts.school_zones is None:
        return _pending(criterion, f"zone dataset {criterion.dataset!r} is not loaded yet")

    boundary = f" ({facts.school_zone_year} boundary)" if facts.school_zone_year else ""

    if not facts.school_zones:
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.UNSATISFIED,
            score=0.0,
            evidence=f"falls outside every zone in {criterion.dataset}{boundary}",
        )

    scored = [
        (name, criterion.zone_scores[name])
        for name in facts.school_zones
        if name in criterion.zone_scores
    ]

    if not scored:
        actual = ", ".join(facts.school_zones)
        if criterion.unlisted_score is None:
            # 未评分 ≠ 差。说清是**表**没覆盖到，而不是这套房子的问题。
            return _pending(
                criterion,
                f"falls within {actual}{boundary}, which is not rated in {criterion.source_note}",
            )
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.SATISFIED if criterion.unlisted_score > 0 else Verdict.UNSATISFIED,
            score=criterion.unlisted_score,
            evidence=(
                f"falls within {actual}{boundary}, unrated in {criterion.source_note} "
                f"— scored at the configured {criterion.unlisted_score:.2f} for unrated zones"
            ),
        )

    name, score = max(scored, key=lambda pair: pair[1])
    others = [n for n, _ in scored if n != name]
    also = f" (also in {', '.join(others)})" if others else ""
    return CriterionAssessment(
        criterion_key=criterion.key,
        verdict=Verdict.SATISFIED if score > 0 else Verdict.UNSATISFIED,
        score=round(score, 4),
        evidence=(
            f"falls within {name}{boundary}, rated {score:.2f} in {criterion.source_note}{also}"
        ),
    )


def evaluate_proximity(criterion: ProximityCriterion, facts: DerivedFacts) -> CriterionAssessment:
    """旅行时间。越小越好，所以 `ideal_minutes .. max_minutes` 构成衰减区间。"""
    minutes = facts.travel_minutes.get(criterion.key)
    if minutes is None:
        return _pending(criterion, "no routing provider configured yet")

    direction = "from" if criterion.from_destination else "to"
    trip = (
        f"{minutes:.0f} min {direction} {criterion.destination_label} "
        f"by {criterion.mode.value} at {criterion.depart_at}"
    )
    if minutes > criterion.max_minutes:
        return CriterionAssessment(
            criterion_key=criterion.key,
            verdict=Verdict.UNSATISFIED,
            score=0.0,
            evidence=f"{trip}, over the {criterion.max_minutes:.0f} min limit",
        )
    score = _band_score(minutes, None, criterion.max_minutes, criterion.ideal_minutes)
    return CriterionAssessment(
        criterion_key=criterion.key,
        verdict=Verdict.SATISFIED,
        score=round(score, 4),
        evidence=trip,
    )


def _pending(criterion: Criterion, reason: str) -> CriterionAssessment:
    """尚未接入的判定。理由要具体到「缺什么」，因为它会展示给用户 ——
    「unknown」本身不是信息，「还没接路由」才是。"""
    return CriterionAssessment(
        criterion_key=criterion.key, verdict=Verdict.UNKNOWN, evidence=reason
    )


def evaluate_criterion(
    criterion: Criterion, listing: dict[str, Any], facts: DerivedFacts | None = None
) -> CriterionAssessment:
    """单条准则 → 判定。

    `semantic` **不在这里** —— 它需要模型，走 Valuation 的批量调用，
    与本模块的零成本判定放在一起会让「哪些判定要花钱」变得看不出来。
    这里为它返回 `UNKNOWN`，由调用方合并模型的判定结果覆盖。
    """
    facts = facts or DerivedFacts()
    match criterion:
        case ThresholdCriterion():
            return evaluate_threshold(criterion, listing, facts)
        case ProximityCriterion():
            return evaluate_proximity(criterion, facts)
        case WithinZoneCriterion():
            return evaluate_within_zone(criterion, facts)
        case ZoneQualityCriterion():
            return evaluate_zone_quality(criterion, facts)
        case SemanticCriterion():
            return _pending(criterion, "awaiting model judgement")
        case _:  # pragma: no cover
            # 新增一种 CriterionKind 而忘了在这里处理，pyright 会在**类型检查阶段**
            # 报错，而不是等到运行时收到一个没人认识的准则。
            assert_never(criterion)


def evaluate_deterministic(
    criteria: list[Criterion], listing: dict[str, Any], facts: DerivedFacts | None = None
) -> list[CriterionAssessment]:
    """一个房源的全部准则判定（不含模型部分）。

    返回顺序与 `criteria` 一致，**每条准则恰好一个判定** —— `aggregate_fit` 靠
    `criterion_key` 关联，缺项会被静默当成「这条不存在」而非「这条判不了」，
    两者对分母的影响完全不同。
    """
    return [evaluate_criterion(c, listing, facts) for c in criteria]


MODEL_JUDGED_KINDS = frozenset({CriterionKind.SEMANTIC})
"""需要模型的准则类型。数一数它在准则集里占多少条，就是这次评分的模型成本下界。"""
