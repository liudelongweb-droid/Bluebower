"""`evaluate_zone_quality` 的四态判定。design.md §5。

**为什么这一处值得先写测试**：四态里中间那两态长得一模一样 —— 都是「没拿到
分」，而它们的正确判定相反：

    school_zones is None    没查过                UNKNOWN
    school_zones == []      查了，不在任何学区内    UNSATISFIED  ← 关于房子的事实
    在学区内，表里没有       没有这所学校的数据      UNKNOWN      ← 关于我们的事实
    在学区内，表里有         查表得分               SATISFIED

把第 2 行也判成 UNKNOWN，一套确实不在任何学区的房子就白白退出了分母；把第 3 行
判成 0 分，评分表的覆盖范围就替代了房源质量去决定排序。两种错都不会报错，
分数看起来完全正常 —— 这正是要把它们各锁一条测试的理由。
"""

from __future__ import annotations

import pytest
from bluebower_contracts import Verdict, ZoneQualityCriterion
from bluebower_curator import DerivedFacts, evaluate_zone_quality

SOURCE = "Better Education 2025 VCE rankings"


def _criterion(**overrides: object) -> ZoneQualityCriterion:
    kwargs: dict[str, object] = {
        "key": "school",
        "label": "Secondary school zone quality",
        "weight": 0.15,
        "dataset": "vic_school_zone_2026_secondary",
        "zone_scores": {"Balwyn High School": 0.95, "Koonung Secondary College": 0.62},
        "source_note": SOURCE,
    }
    kwargs.update(overrides)
    return ZoneQualityCriterion.model_validate(kwargs)


# ══════════════════════════════════════════ 四态


def test_never_looked_up_is_unknown() -> None:
    """`school_zones is None` —— 索引没加载。这是关于**我们**的事实。"""
    assessment = evaluate_zone_quality(_criterion(), DerivedFacts())
    assert assessment.verdict is Verdict.UNKNOWN
    assert assessment.score is None
    assert "not loaded" in assessment.evidence


def test_outside_every_zone_is_unsatisfied() -> None:
    """`school_zones == []` —— 这是关于**房子**的事实，不是缺数据。

    判成 UNKNOWN 的话，一套确实不在任何学区里的房子会退出归一化分母，
    等价于「这条准则对它不适用」，而实际上它是实实在在地不满足。
    """
    assessment = evaluate_zone_quality(_criterion(), DerivedFacts(school_zones=[]))
    assert assessment.verdict is Verdict.UNSATISFIED
    assert assessment.score == 0.0


def test_unrated_zone_is_unknown_not_zero() -> None:
    """默认 `unlisted_score is None`。评分表没覆盖到 ≠ 这所学校差。

    判成 0 分等于让编表人的精力决定房源排序 —— 而这条准则存在的意义
    恰恰是不让用户手动圈定「哪些学校好」。
    """
    facts = DerivedFacts(school_zones=["Some Unrated College"], school_zone_year="2026")
    assessment = evaluate_zone_quality(_criterion(), facts)
    assert assessment.verdict is Verdict.UNKNOWN
    assert assessment.score is None
    # evidence 要说清是**表**没覆盖到，而不是这套房子的问题
    assert "Some Unrated College" in assessment.evidence
    assert SOURCE in assessment.evidence


def test_rated_zone_is_satisfied_with_its_score() -> None:
    facts = DerivedFacts(school_zones=["Balwyn High School"], school_zone_year="2026")
    assessment = evaluate_zone_quality(_criterion(), facts)
    assert assessment.verdict is Verdict.SATISFIED
    assert assessment.score == 0.95
    assert "2026 boundary" in assessment.evidence


# ══════════════════════════════════════════ 分数与边界


def test_scores_are_graded_not_binary() -> None:
    """这条准则与 `within_zone` 的全部区别就在这里。

    Balwyn 0.95 与 Koonung 0.62 的真实差距不是 1 和 0 —— 若两者都被压成
    SATISFIED/1.0，这个类型就没有存在的必要了。
    """
    balwyn = evaluate_zone_quality(_criterion(), DerivedFacts(school_zones=["Balwyn High School"]))
    koonung = evaluate_zone_quality(
        _criterion(), DerivedFacts(school_zones=["Koonung Secondary College"])
    )
    assert balwyn.score == 0.95
    assert koonung.score == 0.62


def test_overlapping_zones_take_the_best_score() -> None:
    """边界重叠或不同年级层。买家能选好的那所，按最差的算会低估这套房子。"""
    facts = DerivedFacts(school_zones=["Koonung Secondary College", "Balwyn High School"])
    assessment = evaluate_zone_quality(_criterion(), facts)
    assert assessment.score == 0.95
    assert "Balwyn High School" in assessment.evidence
    assert "also in Koonung Secondary College" in assessment.evidence


def test_explicit_unlisted_score_is_honoured() -> None:
    """「表外一律算差」是允许的，只是必须显式说出来。"""
    facts = DerivedFacts(school_zones=["Some Unrated College"])
    assessment = evaluate_zone_quality(_criterion(unlisted_score=0.0), facts)
    assert assessment.verdict is Verdict.UNSATISFIED
    assert assessment.score == 0.0

    assessment = evaluate_zone_quality(_criterion(unlisted_score=0.3), facts)
    assert assessment.verdict is Verdict.SATISFIED
    assert assessment.score == 0.3


def test_a_zero_rated_zone_is_unsatisfied() -> None:
    """`CriterionAssessment` 允许 SATISFIED 带 0.0 分，所以这里必须显式判。

    0 分的 SATISFIED 对 `aggregate_fit` 的数值结果没有影响，但它会在看板与
    `fit_rationale` 里显示成「满足」—— 一个 0 分的「满足」是自相矛盾的。
    """
    criterion = _criterion(zone_scores={"Bottom Of The Table SC": 0.0})
    facts = DerivedFacts(school_zones=["Bottom Of The Table SC"])
    assessment = evaluate_zone_quality(criterion, facts)
    assert assessment.verdict is Verdict.UNSATISFIED
    assert assessment.score == 0.0


def test_evidence_carries_the_boundary_year() -> None:
    """学区逐年重划，而发布方明确说明这份数据是为入学决策设计、不适用于房产购买。

    年份不进 evidence，`eval_run.rubric_version` 就分不出「模型变好了」
    和「边界变了」。
    """
    facts = DerivedFacts(school_zones=["Balwyn High School"], school_zone_year="2026")
    assert "2026" in evaluate_zone_quality(_criterion(), facts).evidence


def test_out_of_range_zone_score_is_rejected_at_construction() -> None:
    """质量分必须是 [0, 1] —— 它会直接乘进加权和，一个 3.0 会把总分顶穿。"""
    with pytest.raises(ValueError, match="within"):
        _criterion(zone_scores={"Balwyn High School": 3.0})


# ══════════════════════════════ 缺失时的证据来自「查过什么」


def test_a_missing_field_says_what_was_tried() -> None:
    """UNKNOWN 的证据会展示给用户。「这条房源没有这个字段」读起来像我们没查；
    「地籍查了、文案也读了，都没有」才是关于这套房子的事实。"""
    from bluebower_contracts import ThresholdCriterion
    from bluebower_curator.evaluate import DerivedFacts, evaluate_threshold

    criterion = ThresholdCriterion(
        key="land", label="Land size", weight=0.3, field="land_size_sqm", floor=500
    )
    facts = DerivedFacts(
        unresolved={"land_size_sqm": "land size is not stated anywhere we can check — tried: x, y"}
    )

    assessment = evaluate_threshold(criterion, {"land_size_sqm": None}, facts)

    assert assessment.verdict is Verdict.UNKNOWN
    assert "tried:" in (assessment.evidence or "")


def test_without_a_recorded_reason_it_falls_back() -> None:
    """没走过补数据那几层时（eval 重放、单测），仍要给一句话，不能是空证据。"""
    from bluebower_contracts import ThresholdCriterion
    from bluebower_curator.evaluate import evaluate_threshold

    criterion = ThresholdCriterion(
        key="land", label="Land size", weight=0.3, field="land_size_sqm", floor=500
    )

    assessment = evaluate_threshold(criterion, {"land_size_sqm": None})

    assert assessment.verdict is Verdict.UNKNOWN
    assert "land_size_sqm" in (assessment.evidence or "")
