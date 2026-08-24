"""准则重排的回测。design.md §5.1.1 / §7。

这一层全部是纯算术，所以它值得比调模型的那些路径更严的测试 —— 提案卡上写的
两个数字（0.62 → 0.71）直接决定用户要不要改准则顺序，而它们背后没有任何人。

**四条拒绝比一条提案重要**：一个总能挤出建议的功能会很快被学会忽略，而它挤出来的
那几条在卡片上与真的完全一样。
"""

from __future__ import annotations

from bluebower_contracts import (
    MIN_LABELS,
    CriterionAssessment,
    LabelledListing,
    ThresholdCriterion,
    Verdict,
    measure,
    propose_reordering,
)

LAND = ThresholdCriterion(key="land", label="Land size", field="land_size_sqm", floor=400)
BEDS = ThresholdCriterion(key="beds", label="Bedrooms", field="beds", floor=3)
BATHS = ThresholdCriterion(key="baths", label="Bathrooms", field="baths", floor=2)


def _listing(listing_id: str, *, land: float, beds: float, fit: int) -> LabelledListing:
    """一套房：两条准则各自的满足度 + 人给的 fit。"""
    return LabelledListing(
        listing_id=listing_id,
        assessments=[
            CriterionAssessment(
                criterion_key="land", verdict=Verdict.SATISFIED, score=land, evidence="land"
            ),
            CriterionAssessment(
                criterion_key="beds", verdict=Verdict.SATISFIED, score=beds, evidence="beds"
            ),
        ],
        labelled_fit=fit,
    )


def _beds_actually_matter(n: int = 12) -> list[LabelledListing]:
    """人工 fit 完全跟着 beds 走，land 与它反着来。

    当前顺序是 land 优先（ROC 给 land 0.75、beds 0.25），所以系统排序与标注相悖；
    把 beds 提到前面应当立刻把秩相关拉正。这是「回测有用」的最干净的形状。
    """
    out: list[LabelledListing] = []
    for i in range(n):
        share = i / (n - 1)
        out.append(
            _listing(
                f"L{i:02d}",
                land=1.0 - share,
                beds=share,
                # fit 1–10，跟着 beds 单调上升
                fit=1 + round(share * 9),
            )
        )
    return out


# ══════════════════════════════════════════ 四条拒绝


def test_too_few_labels_means_no_proposal() -> None:
    """**最重要的一条。** n 不到十条时秩相关本身就在乱跳，那时的「最优顺序」
    是对噪音的拟合 —— 与 `quality.MIN_SAMPLE` 拦下 Quality Agent 是同一个理由。"""
    assert propose_reordering([LAND, BEDS], _beds_actually_matter(MIN_LABELS - 1)) is None


def test_labels_with_no_variance_mean_no_proposal() -> None:
    """所有房源标同一个分 —— Spearman 的分母是 0。那不是「不相关」，是算不出来，
    而算不出来的基线没有可比对象。"""
    flat = [_listing(f"L{i}", land=i / 20, beds=1 - i / 20, fit=7) for i in range(12)]
    assert propose_reordering([LAND, BEDS], flat) is None


def test_an_order_that_is_already_right_produces_nothing() -> None:
    """大多数时候正确答案就是「你的顺序没问题」。"""
    listings = _beds_actually_matter()
    assert propose_reordering([BEDS, LAND], listings) is None


def test_a_gain_inside_the_noise_band_is_not_worth_a_card() -> None:
    """两条准则的判定几乎一样时，换顺序改变不了排名 —— 增益是 0，不该有卡片。"""
    same = [
        LabelledListing(
            listing_id=f"L{i}",
            assessments=[
                CriterionAssessment(
                    criterion_key=key, verdict=Verdict.SATISFIED, score=i / 20, evidence="e"
                )
                for key in ("land", "beds")
            ],
            labelled_fit=1 + (i % 10),
        )
        for i in range(12)
    ]
    assert propose_reordering([LAND, BEDS], same) is None


# ══════════════════════════════════════════ 提得出来的那一条


def test_a_real_improvement_is_proposed_with_both_numbers() -> None:
    listings = _beds_actually_matter()
    proposal = propose_reordering([LAND, BEDS], listings)

    assert proposal is not None
    assert (proposal.moved_key, proposal.over_key) == ("beds", "land")
    assert proposal.order == ["beds", "land"]
    assert proposal.gain > 0
    assert proposal.before.spearman_fit is not None
    assert proposal.after.spearman_fit is not None
    assert proposal.after.spearman_fit > proposal.before.spearman_fit


def test_only_adjacent_swaps_are_tried() -> None:
    """全排列在六条准则上就是 720 种，而那 720 个「最优」多半是十来条标注上的
    过拟合。相邻交换只有 n−1 种，且每一种都能用一句人话说清楚。"""
    listings = _beds_actually_matter()
    proposal = propose_reordering([BATHS, LAND, BEDS], listings)

    assert proposal is not None
    moved = proposal.order.index(proposal.moved_key)
    over = proposal.order.index(proposal.over_key)
    assert moved + 1 == over, "被移动的那条只跨过了紧邻的一条"


def test_veto_criteria_do_not_produce_empty_swaps() -> None:
    """否决项不占 ROC 的排位，交换它们算出的指标与基线一模一样 ——
    那会作为一条「改进 0.000」的候选混进来。"""
    veto = ThresholdCriterion(
        key="must_have_land", label="Must have land", field="land_size_sqm", floor=300, veto=True
    )
    proposal = propose_reordering([veto, LAND, BEDS], _beds_actually_matter())
    assert proposal is not None
    assert veto.key not in (proposal.moved_key, proposal.over_key)


# ══════════════════════════════════════════ 指标本身


def test_a_listing_no_criterion_could_judge_leaves_the_comparison() -> None:
    """给它 0 分会把它钉在排名末尾，而那个位置是编造出来的 —— 与 `aggregate_fit`
    把 UNKNOWN 踢出分母是同一条线。"""
    listings = _beds_actually_matter()
    blind = LabelledListing(
        listing_id="BLIND",
        assessments=[
            CriterionAssessment(criterion_key="land", verdict=Verdict.UNKNOWN, evidence="no data"),
            CriterionAssessment(criterion_key="beds", verdict=Verdict.UNKNOWN, evidence="no data"),
        ],
        labelled_fit=9,
    )
    assert measure([LAND, BEDS], [*listings, blind]).scored == len(listings)


def test_precision_is_reported_but_flagged_when_it_cannot_see_the_ranking() -> None:
    """十来条标注、k=10 —— top-10 就是全部候选，precision 与排序无关。
    它照常出现在卡片上，但必须带着「这个数说明不了排序」的标记。"""
    result = measure([LAND, BEDS], _beds_actually_matter(10))
    assert result.precision.degenerate
    assert result.precision.reason
