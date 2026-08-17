"""没有政府基线时的 divergence。design.md §3.4 / §7。

两种来路：`no_market_baseline` 消融臂刻意不查基线，或者这个 suburb 在
`market_baseline` 里没有行（新 suburb）。两者的正确处理相同，而**错误处理只有一种，
且它很吸引人**：把缺失的偏离填成 0。

填 0 之后 `divergence_score` 看起来完全正常，Triage 读到「偏离很小」，于是判不需要
调研 —— 一套完全没有市场参照的房子被当成「定价贴合市场」放行。这正是这个文件要
锁住的东西：**缺证据必须表现成缺证据，不能表现成没有偏离。**
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from bluebower_contracts import MarketContext, NormalizedListing, PropertyType, TrendDirection
from bluebower_curator import compute_divergence

NOW = datetime.now(UTC)


def _listing(**overrides: object) -> NormalizedListing:
    kwargs: dict[str, object] = {
        "source": "rea_saved",
        "source_id": "rea-1",
        "address": "1 Test Street",
        "suburb": "Balwyn North",
        "beds": 4,
        "baths": 2.0,
        "carspaces": 2,
        "property_type": PropertyType.HOUSE,
        "asking_price": 1_800_000,
        "listed_at": NOW - timedelta(days=30),
    }
    kwargs.update(overrides)
    return NormalizedListing.model_validate(kwargs)


def _market(**overrides: object) -> MarketContext:
    kwargs: dict[str, object] = {
        "suburb": "Balwyn North",
        "property_type": PropertyType.HOUSE,
        "vic_median_price": 1_500_000,
        "vic_median_trend_4q": 0.06,
        "baseline_published_at": NOW - timedelta(days=20),
    }
    kwargs.update(overrides)
    return MarketContext.model_validate(kwargs)


def test_with_a_baseline_the_deviation_is_measured() -> None:
    signal = compute_divergence(_listing(), _market())

    assert signal.asking_vs_median_pct == 20.0
    assert signal.trend_direction is TrendDirection.RISING


def test_without_a_baseline_the_deviation_is_none_not_zero() -> None:
    """**本文件最重要的一条。** 0.0 与「要价恰好等于中位价」不可区分 ——
    而后者是一个很强的信号，前者是没有信号。"""
    signal = compute_divergence(_listing(), None)

    assert signal.asking_vs_median_pct is None
    assert signal.asking_vs_avm_pct is None


def test_without_a_baseline_the_trend_is_flat_and_contributes_nothing() -> None:
    """趋势也没了。FLAT 在这里的含义是「不知道」，而 `DivergenceSignal` 上
    trend_direction 没有第四态 —— 所以读的人要靠 `asking_vs_median_pct is None`
    来区分，这也是 Triage prompt 里那句「no baseline」存在的理由。"""
    signal = compute_divergence(_listing(), None)

    assert signal.trend_direction is TrendDirection.FLAT


def test_the_score_drops_to_the_listing_only_signals() -> None:
    """基线拿掉之后，divergence 退化成只看挂牌时长 —— 这正是这一臂要测的：
    政府数据拿掉之后还剩多少判断力。"""
    with_baseline = compute_divergence(_listing(), _market())
    without = compute_divergence(_listing(), None)

    assert without.divergence_score < with_baseline.divergence_score
    # 挂牌 30 天 / 中位 30 天 ⇒ dom_ratio 1.0 ⇒ 该项贡献 0；其余两项已消失
    assert without.divergence_score == 0.0
    assert without.days_on_market_vs_median == 1.0


def test_a_long_listed_property_still_produces_a_signal_without_a_baseline() -> None:
    """不是「没有基线就什么都测不出来」—— 挂牌时长仍然是一个独立信号。
    这条测试防的是过度简化：把 market=None 直接返回一个全空的 signal。"""
    stale = _listing(listed_at=NOW - timedelta(days=120))

    signal = compute_divergence(stale, None)

    assert signal.days_on_market_vs_median == 4.0
    assert signal.divergence_score > 0.0


def test_a_missing_asking_price_and_a_missing_baseline_are_both_none() -> None:
    """两种缺失同时发生 —— 拍卖房源 + 新 suburb。不该崩，也不该出现 0。"""
    signal = compute_divergence(_listing(asking_price=None), None)

    assert signal.asking_vs_median_pct is None
    assert signal.divergence_score == 0.0
