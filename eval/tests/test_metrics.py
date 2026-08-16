"""指标的纯算术部分。见 `eval.metrics`。

**这些是全套评估里唯一不需要数据库、不花模型钱的检查**，所以它们同时是
CI 上的 smoke 层（`pytest eval -m smoke`）。

一半的用例在测「算得对」，另一半在测**「算不出来的时候老实说算不出来」**。
后者更重要：一个静默退化的 precision@10 会给出漂亮且稳定的数字，而没有任何
下游能发现那个数字与排序质量无关。
"""

from __future__ import annotations

import pytest
from eval.metrics import MIN_SPEARMAN_N, average_ranks, precision_at_k, spearman

pytestmark = pytest.mark.smoke


# ══════════════════════════════════════════ 秩


def test_ranks_start_at_one_and_follow_ascending_order() -> None:
    assert average_ranks([30.0, 10.0, 20.0]) == [3.0, 1.0, 2.0]


def test_ties_share_the_average_rank() -> None:
    """**并列必须取平均秩。**

    按出现顺序编号会凭空造出一个排序：三个都标 4 分的房源被排成 1/2/3 名，
    Spearman 于是把标注者根本没表达的偏好当成了信号。四个元素里三个并列，
    它们各拿 (1+2+3)/3 = 2。
    """
    assert average_ranks([5.0, 5.0, 5.0, 9.0]) == [2.0, 2.0, 2.0, 4.0]


def test_single_value_has_rank_one() -> None:
    assert average_ranks([7.0]) == [1.0]


# ══════════════════════════════════════════ Spearman


def test_perfect_agreement_is_one() -> None:
    assert spearman([1.0, 2.0, 3.0, 4.0], [10.0, 20.0, 30.0, 40.0]) == pytest.approx(1.0)


def test_perfect_disagreement_is_minus_one() -> None:
    assert spearman([1.0, 2.0, 3.0, 4.0], [40.0, 30.0, 20.0, 10.0]) == pytest.approx(-1.0)


def test_it_is_rank_based_not_value_based() -> None:
    """秩相关只看顺序 —— 非线性但单调的关系应当是满分 1.0。

    这条把 Spearman 与 Pearson 分开：Pearson 在这组数上给不到 1。选秩相关正是
    因为 fit_score（0–100）与人工标签（1–10）之间没有理由是线性的。
    """
    assert spearman([1.0, 2.0, 3.0, 4.0], [1.0, 4.0, 900.0, 10_000.0]) == pytest.approx(1.0)


def test_too_few_points_is_none_not_zero() -> None:
    """两个点的 ρ 恒为 ±1 —— 那不是相关性，是点数不够。"""
    assert MIN_SPEARMAN_N == 3
    assert spearman([1.0, 2.0], [2.0, 1.0]) is None
    assert spearman([], []) is None


def test_zero_variance_is_none_not_zero() -> None:
    """标注者全给 4 分（或候选确实高度同质）→ 分母为零。

    返回 0.0 是在断言「毫无相关性」，而实际情况是「这个数算不出来」。
    两者在曲线上长得一样，但一个是结论、一个是缺数据 —— 与 `Verdict.UNKNOWN`
    同一条线。
    """
    assert spearman([1.0, 2.0, 3.0], [4.0, 4.0, 4.0]) is None
    assert spearman([7.0, 7.0, 7.0], [1.0, 2.0, 3.0]) is None


def test_mismatched_lengths_raise() -> None:
    """分数与标签对不齐说明上游配对错了。静默按较短的那个截断会算出一个
    看起来正常的数 —— 那正是最糟的失败方式。"""
    with pytest.raises(ValueError, match="equal-length"):
        spearman([1.0, 2.0, 3.0], [1.0, 2.0])


# ══════════════════════════════════════════ precision@k


def test_counts_hits_in_the_top_k() -> None:
    ranked = [f"L{i}" for i in range(1, 21)]
    relevant = {"L1", "L2", "L15", "L16"}
    at_k = precision_at_k(ranked, relevant, k=10)
    assert at_k.hits == 2
    assert at_k.value == pytest.approx(0.2)
    assert at_k.k == 10
    assert not at_k.degenerate


def test_ranking_actually_matters_when_the_sample_is_big_enough() -> None:
    """把相关项排到前面和排到后面必须给出不同的分数。

    这条是 precision@k 存在的**全部理由**，也是下面那些退化用例要防的东西。
    """
    relevant = {"L1", "L2", "L3"}
    good = [f"L{i}" for i in range(1, 31)]
    bad = list(reversed(good))
    assert precision_at_k(good, relevant, k=10).value > precision_at_k(bad, relevant, k=10).value


def test_sample_smaller_than_k_is_flagged_degenerate() -> None:
    """⚠️ **这是本仓库当下的真实处境**：6 套候选、k=10。

    系统的 top-10 就是全部 6 套，于是 precision 变成「相关数 / 6」——
    把排序完全打乱也是同一个数。它不会报错，也不是 0 或 1 这种可疑值，
    而是一个看起来合理的 0.5。
    """
    ranked = [f"L{i}" for i in range(1, 7)]
    relevant = {"L1", "L4", "L6"}
    at_k = precision_at_k(ranked, relevant, k=10)

    assert at_k.degenerate
    assert at_k.n == 6
    assert at_k.k == 6  # 分母收缩到 n，不是 10
    assert at_k.value == pytest.approx(0.5)
    assert "does not depend on the ranking" in at_k.reason

    # 顺序反过来，数字一模一样 —— 这就是「退化」的字面含义
    assert precision_at_k(list(reversed(ranked)), relevant, k=10).value == at_k.value


def test_nothing_relevant_is_degenerate() -> None:
    """一条都没标到 4 分以上时 precision 恒为 0 —— 那是标注的状态，不是排序的质量。"""
    at_k = precision_at_k([f"L{i}" for i in range(1, 31)], set(), k=10)
    assert at_k.value == 0.0
    assert at_k.degenerate
    assert "no listing was labelled relevant" in at_k.reason


def test_everything_relevant_is_degenerate() -> None:
    """全标 5 分时 precision 恒为 1 —— 同样分不出好坏。"""
    ranked = [f"L{i}" for i in range(1, 31)]
    at_k = precision_at_k(ranked, set(ranked), k=10)
    assert at_k.value == 1.0
    assert at_k.degenerate
    assert "every listing was labelled relevant" in at_k.reason


def test_no_pairs_at_all_does_not_divide_by_zero() -> None:
    """标签与分数一条都对不上（跑之前忘了评分）。"""
    at_k = precision_at_k([], {"L1"}, k=10)
    assert at_k.value == 0.0
    assert at_k.degenerate
    assert at_k.k == 0


def test_detail_carries_enough_to_question_the_number() -> None:
    """`detail` 会原样进 `eval_metric` —— 看板上的每个 0.5 都要能被追问
    「几个里的几个」。只落一个 float 是这个指标最常见也最容易骗人的用法。"""
    detail = precision_at_k([f"L{i}" for i in range(1, 7)], {"L1"}, k=10).as_detail()
    assert detail["n"] == 6
    assert detail["k"] == 6
    assert detail["relevant"] == 1
    assert detail["hits"] == 1
    assert detail["degenerate"] is True
    assert detail["reason"]
