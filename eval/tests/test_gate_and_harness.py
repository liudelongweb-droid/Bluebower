"""门禁的比较规则与 harness 的指标组装。见 `eval.gate` / `eval.harness`。

两处都被刻意写成纯函数（`compare` 与 `compute_metrics` 都不碰数据库），
就是为了能在这里测。门禁的行为最需要锁死：一个会随机报红的门禁，一个月内
就会被所有人当成噪音绕过，而那比没有门禁更糟。
"""

from __future__ import annotations

import pytest
from eval.gate import compare
from eval.harness import ScoredListing, compute_metrics
from eval.labels import GoldenSet, Label

pytestmark = pytest.mark.smoke


def _golden(*rows: tuple[str, int | None, int | None]) -> GoldenSet:
    """`(listing_id, fit 1–10 或 None, 成交价或 None)`。

    ⚠️ 第三项**是成交价，不是 1–10 的评分** —— value 轴的地面真相是市场给的
    数字，不是人的感觉。写成评分会让指标退化成「模型与自己一致」。
    """
    return GoldenSet(
        [Label(lid, f"{lid} St", fit, sold, "smoke") for lid, fit, sold in rows],
        "test",
    )


def _scored(listing_id: str, fit: float, value: float, asking: int | None = 1_000_000):
    return ScoredListing(listing_id, fit, value, asking)


# ══════════════════════════════════════════ gate.compare


def test_no_change_passes() -> None:
    metrics = {"precision_at_10_fit": (0.8, True)}
    assert compare(metrics, metrics, 0.05) == []


def test_improvement_passes() -> None:
    """门禁只管下降。涨了当然放行 —— 但也不因此提高基线，那是 `--max-regression`
    的语义（相对上一次），不是「历史最好」。"""
    assert compare({"m": (0.9, True)}, {"m": (0.7, True)}, 0.05) == []


def test_drop_within_threshold_passes() -> None:
    """小幅波动是 golden set 小时的常态，不该每次都红。"""
    assert compare({"m": (0.78, True)}, {"m": (0.80, True)}, 0.05) == []


def test_drop_beyond_threshold_fails_and_says_both_numbers() -> None:
    failures = compare({"m": (0.60, True)}, {"m": (0.80, True)}, 0.05)
    assert len(failures) == 1
    assert "0.8000 -> 0.6000" in failures[0]


def test_ungated_metric_is_ignored() -> None:
    """退化的 precision@10 掉一半也不该拦人。

    对一个不看排序的数字设阈值，拦不住任何回归，只会在样本数变动时随机地红。
    是否受管由写入方标在 `detail.gated` 上。
    """
    assert compare({"m": (0.1, False)}, {"m": (0.9, False)}, 0.05) == []


def test_metric_that_stopped_being_computable_is_a_regression() -> None:
    """上次有 `spearman_fit`、这次没有 —— 通常是覆盖率塌了，或标签一侧失去方差。

    只比较两边都存在的指标会把这件事当成无事发生，而它是实实在在的退步。
    """
    failures = compare({}, {"spearman_fit": (0.7, True)}, 0.05)
    assert len(failures) == 1
    assert "now missing" in failures[0]


def test_new_metric_does_not_fail_the_gate() -> None:
    """基线里没有的指标不参与比较 —— 新加一个指标不该让第一次引入它的那个 PR 红。

    ⚠️ 比较是**以基线为准**遍历的，所以这里必须让旧指标仍然存在。只留新指标
    会同时触发上一条规则（旧指标消失 = 回归），那是另一件事。
    """
    baseline = {"m": (0.5, True)}
    current = {"m": (0.5, True), "brand_new": (0.1, True)}
    assert compare(current, baseline, 0.05) == []


def test_all_regressions_are_reported_not_just_the_first() -> None:
    """一次看全，否则修一个红一个，来回三轮。"""
    baseline = {"a": (0.9, True), "b": (0.9, True), "c": (0.9, True)}
    current = {"a": (0.1, True), "b": (0.9, True), "c": (0.2, True)}
    assert len(compare(current, baseline, 0.05)) == 2


# ══════════════════════════════════════════ harness.compute_metrics


def test_coverage_is_always_gated() -> None:
    """覆盖率下降是「指标突然变好」最常见的来源，所以它无条件受管 ——
    哪怕样本少到 precision 退化，覆盖率本身仍然是可信且可比的。"""
    golden = _golden(("a", 5, None), ("b", 2, None))
    metrics = {m.name: m for m in compute_metrics(golden, [_scored("a", 90.0, 90.0)])}
    assert metrics["coverage_fit"].value == pytest.approx(0.5)
    assert metrics["coverage_fit"].gated


def test_the_two_axes_report_coverage_separately() -> None:
    """fit 标了三条、只有一条卖掉了 —— 两个覆盖率必须分开报。

    合成一个会让 value 轴「只有 1 个样本」被 fit 轴的充足掩盖过去，而 value 轴
    的指标恰恰是最先不可信的那个（房子得先卖掉）。
    """
    golden = _golden(("a", 5, 1_100_000), ("b", 4, None), ("c", 2, None))
    scored = [_scored("a", 90.0, 90.0), _scored("b", 60.0, 60.0), _scored("c", 30.0, 30.0)]
    metrics = {m.name: m for m in compute_metrics(golden, scored)}
    assert metrics["coverage_fit"].detail == {"scored": 3, "labelled": 3}
    assert metrics["coverage_value"].detail == {"scored_and_sold": 1, "sold": 1}


def test_no_sales_yet_leaves_the_value_axis_uncomputable() -> None:
    """**当下的真实状态**：一套都还没卖。

    这不是失败 —— 两个 value 指标为 None，`write_run` 因此不落行，曲线上不会
    出现一个假的起点。fit 轴照常有数。
    """
    golden = _golden(("a", 5, None), ("b", 4, None), ("c", 2, None))
    scored = [_scored("a", 90.0, 90.0), _scored("b", 60.0, 60.0), _scored("c", 30.0, 30.0)]
    metrics = {m.name: m for m in compute_metrics(golden, scored)}
    assert metrics["spearman_value"].value is None
    assert metrics["precision_at_10_value"].value is None
    assert metrics["spearman_fit"].value is not None


def test_value_axis_is_scored_against_realised_premium() -> None:
    """value 轴比的是**成交价相对挂牌价的溢价率**，不是任何主观评分。

    三套挂牌价相同、成交价依次走高，value_score 也依次走高 → ρ = +1。
    fit 标签全部相同，所以若代码误拿 fit 那一侧去算，这里会变成 None。
    """
    golden = _golden(
        ("cheap", 1, 1_200_000),  # +20%
        ("fair", 1, 1_000_000),  # 0%
        ("dear", 1, 900_000),  # −10%
    )
    scored = [
        _scored("cheap", 10.0, 95.0),
        _scored("fair", 10.0, 50.0),
        _scored("dear", 10.0, 20.0),
    ]
    metrics = {m.name: m for m in compute_metrics(golden, scored)}
    assert metrics["spearman_value"].value == pytest.approx(1.0)
    # 「相关」= 成交价不低于挂牌价 → cheap 与 fair，dear 不算
    assert metrics["precision_at_10_value"].detail["relevant"] == 2


def test_a_sold_listing_without_an_asking_price_is_dropped_not_zeroed() -> None:
    """缺挂牌价算不了溢价率。当 0 会让它变成「成交价等于挂牌价」，
    凭空造出一个中性观测。"""
    golden = _golden(("a", 3, 1_100_000), ("b", 3, 1_000_000))
    metrics = {
        m.name: m
        for m in compute_metrics(
            golden, [_scored("a", 50.0, 50.0), _scored("b", 50.0, 50.0, asking=None)]
        )
    }
    assert metrics["coverage_value"].detail == {"scored_and_sold": 1, "sold": 2}


def test_small_sample_marks_precision_ungated() -> None:
    """当下的真实处境：6 套候选、k=10。指标照样算、照样落库，但不设门禁。"""
    golden = _golden(*[(f"L{i}", 5 if i < 3 else 1, None) for i in range(6)])
    scored = [_scored(f"L{i}", 90.0 - i, 50.0) for i in range(6)]
    metrics = {m.name: m for m in compute_metrics(golden, scored)}

    assert metrics["precision_at_10_fit"].value is not None
    assert not metrics["precision_at_10_fit"].gated
    assert metrics["precision_at_10_fit"].detail["degenerate"] is True


def test_spearman_that_cannot_be_computed_is_none_and_ungated() -> None:
    """标签一侧全相同 → 方差为零。`None` 的指标不会落库（见 `write_run`），
    因为「算不出来」在曲线上应当是没有点，而不是一个位置暧昧的点。"""
    golden = _golden(("a", 3, None), ("b", 3, None), ("c", 3, None))
    scored = [_scored(lid, s, s) for lid, s in (("a", 90.0), ("b", 60.0), ("c", 30.0))]
    metrics = {m.name: m for m in compute_metrics(golden, scored)}
    assert metrics["spearman_fit"].value is None
    assert not metrics["spearman_fit"].gated


def test_unscored_listings_lower_coverage_but_do_not_enter_the_ranking() -> None:
    """没跑到分数的房源不能当 0 分参与排名 —— 那会把「预算熔断了」变成
    「这套房子很差」。它只该体现在覆盖率上。"""
    golden = _golden(("a", 5, None), ("b", 5, None), ("c", 1, None))
    metrics = {m.name: m for m in compute_metrics(golden, [_scored("a", 90.0, 90.0)])}
    assert metrics["coverage_fit"].value == pytest.approx(1 / 3)
    assert metrics["precision_at_10_fit"].detail["n"] == 1
