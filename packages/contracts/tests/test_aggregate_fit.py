"""`aggregate_fit` 的归一化。design.md §5。

**为什么这一处值得先写测试**：它的错误方式全是静默的。把 `UNKNOWN` 当 0 分算，
分数看起来完全正常 —— 一个 62 分和一个 78 分都是合法的 fit_score，没有任何
异常、日志或类型错误会提示那 62 分是把「判不了」当成「不满足」算出来的。
唯一能发现它的方式是有人手算一遍。

所以下面每条测试锁的都是一个**看不出来的**行为，而不是接口形状。
"""

from __future__ import annotations

from bluebower_contracts import CriterionAssessment, Verdict, aggregate_fit


def _a(key: str, verdict: Verdict, score: float | None = None) -> CriterionAssessment:
    return CriterionAssessment(
        criterion_key=key, verdict=verdict, score=score, evidence=f"test fixture for {key}"
    )


def test_full_marks_normalise_to_100() -> None:
    """权重本身不是分数的上限 —— 分母是被判准则的权重和，不是 1.0。

    权重 0.3 的准则全部满足时应当是 100 分而不是 30 分。这条看似显然，
    但它正是「Σ(w·s) 忘了除以 Σ(w)」那个 bug 的唯一症状。
    """
    fit = aggregate_fit([_a("land", Verdict.SATISFIED, 1.0)], {"land": 0.3})
    assert fit.value == 100.0
    assert fit.covered_weight == 1.0
    assert fit.unknown_keys == []


def test_unknown_leaves_the_denominator_rather_than_scoring_zero() -> None:
    """§5 `Verdict` docstring 里那个「最容易犯且最难发现的错」。

    两条准则各 0.5 权重，一条满分、一条判不了：
      正确  = 100（满分那条的加权平均）
      错误  = 50（把 UNKNOWN 当 0 分）
    两个都是合法的 fit_score，而 50 分会让文案写得简略的房源被系统性低估。
    """
    fit = aggregate_fit(
        [_a("land", Verdict.SATISFIED, 1.0), _a("renovated", Verdict.UNKNOWN)],
        {"land": 0.5, "renovated": 0.5},
    )
    assert fit.value == 100.0
    assert fit.covered_weight == 0.5
    assert fit.unknown_keys == ["renovated"]


def test_unsatisfied_stays_in_the_denominator() -> None:
    """与上一条成对，缺一条都不构成保护。

    只测 UNKNOWN 退出分母的话，「所有判定都退出分母」也能通过 —— 那样每套房子
    都是 100 分。UNSATISFIED 必须**留在**分母里并贡献它的 0 分。
    """
    fit = aggregate_fit(
        [_a("land", Verdict.SATISFIED, 1.0), _a("commute", Verdict.UNSATISFIED, 0.0)],
        {"land": 0.5, "commute": 0.5},
    )
    assert fit.value == 50.0
    assert fit.covered_weight == 1.0
    assert fit.unknown_keys == []


def test_average_is_weighted_not_counted() -> None:
    """0.75 的准则满分、0.25 的准则零分 → 75，不是 50。"""
    fit = aggregate_fit(
        [_a("land", Verdict.SATISFIED, 1.0), _a("commute", Verdict.UNSATISFIED, 0.0)],
        {"land": 0.75, "commute": 0.25},
    )
    assert fit.value == 75.0


def test_partial_scores_carry_through() -> None:
    """`_band_score` 的输出是 [0,1] 的小数，不是二值 —— 0.6 要真的算成 0.6。"""
    fit = aggregate_fit([_a("land", Verdict.SATISFIED, 0.6)], {"land": 1.0})
    assert fit.value == 60.0


def test_nothing_judged_yields_no_score_not_zero() -> None:
    """`FitScore.value is None` 与 `value == 0.0` 是两件事。

    给 0 是在编造信息，而 0 分会在看板上排到最前面 —— 那正是
    27 Rob Roy Road 出现的位置。
    """
    fit = aggregate_fit(
        [_a("land", Verdict.UNKNOWN), _a("renovated", Verdict.UNKNOWN)],
        {"land": 0.5, "renovated": 0.5},
    )
    assert fit.value is None
    assert fit.covered_weight == 0.0
    assert sorted(fit.unknown_keys) == ["land", "renovated"]


def test_assessment_without_a_weight_is_ignored_not_fatal() -> None:
    """准则可以被用户删除，而历史评估里仍留着它的判定。

    那些判定应当被忽略（权重 0），不该让整次聚合失败 —— 一次准则删除不该
    把过去所有房源的分数变成异常。
    """
    fit = aggregate_fit(
        [_a("land", Verdict.SATISFIED, 1.0), _a("deleted", Verdict.UNSATISFIED, 0.0)],
        {"land": 0.5},
    )
    assert fit.value == 100.0
    assert fit.covered_weight == 1.0


def test_zero_weight_unknown_is_not_reported() -> None:
    """`unknown_keys` 是展示给用户的「这几条判不了」。

    一条权重为 0 的准则判不了对分数毫无影响，把它列出来只会让用户去修一个
    不存在的问题。
    """
    fit = aggregate_fit(
        [_a("land", Verdict.SATISFIED, 1.0), _a("ignored", Verdict.UNKNOWN)],
        {"land": 1.0, "ignored": 0.0},
    )
    assert fit.unknown_keys == []
    assert fit.covered_weight == 1.0


def test_empty_criterion_set_does_not_divide_by_zero() -> None:
    """空准则集是真实状态（新用户还没配），不该抛 ZeroDivisionError。"""
    fit = aggregate_fit([], {})
    assert fit.value is None
    assert fit.covered_weight == 0.0


def test_covered_weight_divides_by_total_not_judged_weight() -> None:
    """覆盖率是「分数建立在多少准则之上」，所以分母必须是**总**权重。

    分母写成已判权重的话它恒等于 1.0，而 `MIN_COVERED_FOR_CONFIDENCE`
    那个降级判据就永远不会触发 —— 又是一个不报错的失效。
    """
    fit = aggregate_fit(
        [
            _a("a", Verdict.SATISFIED, 1.0),
            _a("b", Verdict.UNKNOWN),
            _a("c", Verdict.UNKNOWN),
        ],
        {"a": 0.2, "b": 0.5, "c": 0.3},
    )
    assert fit.covered_weight == 0.2
    assert fit.value == 100.0
