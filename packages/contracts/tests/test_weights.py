"""Rank-Order Centroid。见 `bluebower_contracts.weights`。

ROC 的错误方式和 `aggregate_fit` 一样是静默的：把公式写成 `w_i = 1/i` 再归一化
（一个常见的近似），六条准则时得到 `[0.408, 0.204, 0.136, …]` —— 第一名几乎
不变，看不出任何异常，但整条曲线的形状错了。所以这里逐个位次对着公式验。
"""

from __future__ import annotations

import itertools

import pytest
from bluebower_contracts import (
    SemanticCriterion,
    ThresholdCriterion,
    WeightSource,
    rank_order_centroid,
    weights_from_ranking,
)


def test_single_criterion_takes_everything() -> None:
    assert rank_order_centroid(1) == [1.0]


def test_two_criteria_split_three_to_one() -> None:
    """`w₁ = ½(1 + ½) = 0.75`，`w₂ = ½(½) = 0.25`。手算得出，不是回填的期望值。"""
    assert rank_order_centroid(2) == [0.75, 0.25]


def test_six_criteria_match_the_formula() -> None:
    """种子准则集就是六条 —— 这组数会真的出现在数据库里。"""
    assert rank_order_centroid(6) == [0.4083, 0.2417, 0.1583, 0.1028, 0.0611, 0.0278]


def test_weights_sum_to_one() -> None:
    """ROC 按定义是单纯形上的一点。舍入到四位后允许有 1e-3 的偏差 ——
    `aggregate_fit` 本来就用实际权重和做分母，不依赖精确的 1。"""
    for n in range(1, 20):
        assert sum(rank_order_centroid(n)) == pytest.approx(1.0, abs=1e-3)


def test_weights_strictly_decrease() -> None:
    """排序的全部信息就是「前面的比后面的重要」。出现并列或反转，
    这个函数就在表达一件它没被告知的事。"""
    weights = rank_order_centroid(8)
    assert all(a > b for a, b in itertools.pairwise(weights))


def test_not_the_reciprocal_approximation() -> None:
    """⚠️ 防的是把 `w_i = (1/n)·Σ(j=i..n) 1/j` 写成「1/i 再归一化」。

    两者的第一名几乎一样（0.4083 vs 0.4082），差别全在尾部：
    真 ROC 的第六名是 0.0278，近似式给 0.0680 —— 差 2.4 倍。
    只对第一名断言的测试抓不到这个错。
    """
    assert rank_order_centroid(6)[-1] == 0.0278


def test_zero_criteria_is_not_an_error() -> None:
    """全是否决项，或者准则集还空着 —— 都是真实状态。"""
    assert rank_order_centroid(0) == []
    assert rank_order_centroid(-1) == []


# ══════════════════════════════════════════ 套到准则上


def _threshold(key: str, *, veto: bool = False, weight: float = 0.0) -> ThresholdCriterion:
    return ThresholdCriterion(
        key=key, label=key.title(), field="land_size_sqm", floor=1, veto=veto, weight=weight
    )


def test_list_order_is_the_ranking() -> None:
    """不引入单独的 `rank` 字段 —— 有了它就有了「顺序与 rank 不一致」这种无解状态。"""
    ranked = weights_from_ranking([_threshold("a"), _threshold("b"), _threshold("c")])
    assert [c.key for c in ranked] == ["a", "b", "c"]
    assert [c.weight for c in ranked] == [0.6111, 0.2778, 0.1111]


def test_source_and_rationale_are_stamped() -> None:
    """每个权重都要能回答「你凭什么是这个值」。"""
    ranked = weights_from_ranking([_threshold("a"), _threshold("b")])
    assert ranked[0].weight_source is WeightSource.USER_RANKING
    assert ranked[0].weight_rationale is not None
    assert "Ranked 1 of 2" in ranked[0].weight_rationale
    # 「加一条准则会让所有权重变」是用户下次的唯一解释来源
    assert "changes every weight" in ranked[0].weight_rationale


def test_veto_criteria_keep_their_place_but_take_no_weight() -> None:
    """否决项走硬过滤。让它占一个排位会挤压其余准则 —— 一条已经能直接淘汰
    房源的准则不该在加权和里再占 0.24。

    但它必须**留在列表原位**，否则调用方会以为准则被删了。
    """
    ranked = weights_from_ranking(
        [_threshold("a"), _threshold("must", veto=True, weight=0.0), _threshold("b")]
    )
    assert [c.key for c in ranked] == ["a", "must", "b"]
    assert ranked[1].weight == 0.0
    # 两条非否决准则 → 0.75 / 0.25，而不是三条的 0.6111 / 0.1111
    assert [ranked[0].weight, ranked[2].weight] == [0.75, 0.25]


def test_incoming_weights_are_overwritten() -> None:
    """`weight` 不是客户端能写的字段。带着一个数字进来，出去时是排位算出的那个。"""
    ranked = weights_from_ranking([_threshold("a", weight=0.9), _threshold("b", weight=0.9)])
    assert [c.weight for c in ranked] == [0.75, 0.25]


def test_idempotent() -> None:
    """重排一次就多写一个版本，而重复保存不该让权重漂移。"""
    once = weights_from_ranking([_threshold("a"), _threshold("b"), _threshold("c")])
    twice = weights_from_ranking(once)
    assert [c.weight for c in once] == [c.weight for c in twice]


def test_reordering_changes_every_weight() -> None:
    """这正是「不做 ROC 就把增删功能架空了」那句话的具体形式。"""
    original = weights_from_ranking([_threshold("a"), _threshold("b"), _threshold("c")])
    moved = weights_from_ranking([_threshold("c"), _threshold("a"), _threshold("b")])
    assert {c.key: c.weight for c in original} == {"a": 0.6111, "b": 0.2778, "c": 0.1111}
    assert {c.key: c.weight for c in moved} == {"c": 0.6111, "a": 0.2778, "b": 0.1111}


def test_kind_specific_fields_survive_the_copy() -> None:
    """`model_copy` 走的是判别联合 —— 一条 semantic 准则出来还得是 semantic，
    `description` 不能在复制中丢掉（它直接进 prompt）。"""
    semantic = SemanticCriterion(key="condition", label="Move-in ready", description="renovated")
    ranked = weights_from_ranking([semantic])
    assert isinstance(ranked[0], SemanticCriterion)
    assert ranked[0].description == "renovated"
