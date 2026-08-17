"""Quality Agent 的确定性那一半。design.md §3.5。

这里锁住的是**什么时候不该问模型**。指标动了不等于系统变了：golden set 只有几条
时，秩相关会因为一条房源换位而剧烈跳动，而模型被要求解释这种跳动时一定能给出
一段读起来很有道理的因果 —— 那段话会进 PR 描述，并引出一次针对噪音的 prompt 修改。

所以「拒绝回答」是这个 agent 的一等行为，它值得比诊断本身更严密的测试。
"""

from __future__ import annotations

import pytest
from bluebower_contracts import MetricDelta, QualityReview
from bluebower_curator import MIN_SAMPLE, insufficient, metric_deltas
from pydantic import ValidationError

ALL_HIGHER = {"spearman_fit", "spearman_value", "precision_at_10_fit"}


# ══════════════════════════════════════════ 指标差（纯算术）


def test_direction_decides_regression_not_the_sign() -> None:
    deltas = metric_deltas(
        {"spearman_fit": 0.80, "cost_usd": 0.10},
        {"spearman_fit": 0.50, "cost_usd": 0.40},
        higher_is_better={"spearman_fit"},
    )
    by_name = {d.name: d for d in deltas}

    assert by_name["spearman_fit"].regressed, "掉了 0.30 的相关性是回归"
    assert by_name["cost_usd"].regressed, "成本涨了 0.30 也是回归 —— 方向相反"


def test_small_moves_are_noise_not_regressions() -> None:
    """指标本身有抖动。把每一次 0.01 都报成回归，等于教人忽略这个 agent。"""
    deltas = metric_deltas(
        {"spearman_fit": 0.80}, {"spearman_fit": 0.78}, higher_is_better=ALL_HIGHER
    )
    assert not deltas[0].regressed
    assert deltas[0].delta == pytest.approx(-0.02)


def test_metrics_present_in_only_one_run_are_skipped() -> None:
    """新增指标没有可比对象。把它当成「从 0 涨上来」会在报告里造出一条假的改进。"""
    deltas = metric_deltas(
        {"spearman_fit": 0.8}, {"spearman_fit": 0.8, "brand_new": 0.9}, higher_is_better=ALL_HIGHER
    )
    assert [d.name for d in deltas] == ["spearman_fit"]


# ══════════════════════════════════════════ 什么时候不问模型


def _delta(name: str, before: float, after: float, regressed: bool = True) -> MetricDelta:
    return MetricDelta(
        name=name, before=before, after=after, delta=after - before, regressed=regressed
    )


def test_a_tiny_golden_set_short_circuits_before_the_model() -> None:
    """**本文件最重要的一条。** n=4 上的秩相关翻个身是常态，不是信号。"""
    review = insufficient(4, [_delta("spearman_fit", -0.95, 0.40)])

    assert review is not None
    assert review.verdict == "insufficient_data"
    assert review.suspected_cause == "golden_set_too_small"
    assert str(MIN_SAMPLE) in review.diagnosis


def test_no_movement_short_circuits_too() -> None:
    """没有要诊断的东西时调一次模型，换回来的是一句「一切正常」。"""
    review = insufficient(50, [_delta("spearman_fit", 0.80, 0.81, regressed=False)])

    assert review is not None
    assert review.verdict == "noise"


def test_a_real_regression_on_enough_data_goes_to_the_model() -> None:
    assert insufficient(50, [_delta("spearman_fit", 0.80, 0.40)]) is None


# ══════════════════════════════════════════ 契约层的那道锁


def test_insufficient_data_may_not_carry_a_fix() -> None:
    """样本不足时提出的「改法」是对噪音的拟合 —— 而它读起来与一条真正的洞察
    一模一样，到了 PR 描述里就再也分不出来。所以契约层直接拒收。"""
    with pytest.raises(ValidationError, match="must not carry proposed_change"):
        QualityReview(
            verdict="insufficient_data",
            diagnosis="only four labelled listings",
            suspected_cause="golden_set_too_small",
            proposed_change="soften the land weighting in the valuation prompt",
        )


def test_a_regression_verdict_needs_evidence() -> None:
    with pytest.raises(ValidationError, match="needs evidence"):
        QualityReview(
            verdict="regression",
            diagnosis="fit correlation fell",
            suspected_cause="prompt",
            evidence=[],
        )


def test_the_short_circuit_reviews_satisfy_their_own_contract() -> None:
    """`insufficient()` 构造的两个 review 必须自己也过校验 —— 否则这条本该省钱的
    路径会在真正触发时抛 ValidationError，而它只在样本不足时才走到。"""
    for review in (insufficient(1, [_delta("spearman_fit", 0.1, 0.9)]), insufficient(99, [])):
        assert review is not None
        assert review.proposed_change is None
