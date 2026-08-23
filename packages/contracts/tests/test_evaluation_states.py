"""卡片上的两台状态机。见 `bluebower_contracts.evaluation`。

**它们正交，不该合并**：`LabelState` 讲「你标了没有、标的还算不算数」，
`ValueState` 讲「市场裁决了没有」。fit 的真相来自用户，value 的真相来自市场，
两者的进度互不相干 —— 一套早就评过 5 分的房子可能一年不卖，一套没人看过的
可能上周就成交了。

判定住在契约层而不是 React 组件里，所以它能在这里被测。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from bluebower_contracts import (
    LabelState,
    ListingLabel,
    ValueState,
    resolved_sold_price,
    value_state,
)

NOW = datetime(2026, 8, 16, tzinfo=UTC)


def _label(**overrides: object) -> ListingLabel:
    kwargs: dict[str, object] = {
        "listing_id": "rea-1",
        "fit": 8,
        "labelled_at": NOW,
        "preference_version": 3,
        "criterion_set_version": 2,
    }
    kwargs.update(overrides)
    return ListingLabel.model_validate(kwargs)


# ══════════════════════════════════════════ ValueState


def test_on_market_is_a_conjecture() -> None:
    """还在市场上时 `value_score` 没有被任何东西验证过。

    不把这一档单独标出来，一个 78 分在卡片上永远读起来像结论。
    """
    assert value_state("still_listed", None) is ValueState.CONJECTURE


def test_under_offer_is_still_unverified() -> None:
    """价格已定但未公开 —— 快揭晓了，但还没有。"""
    assert value_state("under_offer", None) is ValueState.UNDER_OFFER


def test_sold_without_a_price_is_the_one_that_needs_you() -> None:
    """五档里**唯一需要用户动作**的一档。

    政府只发布 suburb 中位价、不发布逐笔成交，所以这个数只能手工录 ——
    界面上它必须与其余四档看起来不同。
    """
    assert value_state("sold", None) is ValueState.AWAITING_PRICE


def test_sold_with_a_price_is_ground_truth() -> None:
    assert value_state("sold", 1_850_000) is ValueState.VERIFIED


def test_withdrawn_is_not_the_same_as_still_waiting() -> None:
    """⚠️ 这条边是整个枚举最重要的一条。

    `CONJECTURE` 与 `UNVERIFIABLE` 都「没有真相」，但一个在等、一个等不到。
    把撤下的房源显示成「推测」，等于让一条永远不会兑现的断言一直挂在看板上
    等一个不会到来的裁决。
    """
    assert value_state("withdrawn", None) is ValueState.UNVERIFIABLE
    assert value_state("withdrawn", None) is not ValueState.CONJECTURE


def test_a_recorded_price_beats_a_stale_scraped_status() -> None:
    """房源状态来自采集（会滞后、会漏），录进来的价格是人给出的断言。

    显示 still_listed 却有成交价，多半是场外成交或状态没更新 —— 相信数字。
    """
    assert value_state("still_listed", 1_850_000) is ValueState.VERIFIED
    assert value_state("withdrawn", 1_850_000) is ValueState.VERIFIED


def test_unknown_status_falls_back_to_conjecture() -> None:
    """采集端加一个新状态时不该炸 —— 未知状态按「还没裁决」处理是安全的默认。"""
    assert value_state("some_new_status", None) is ValueState.CONJECTURE


# ══════════════════════════════════════════ LabelState


def test_no_fit_is_unlabelled() -> None:
    """`sold_price` 单独存在不算「评过」—— 那是 value 轴的事，两轴各算各的。"""
    assert _label(fit=None, sold_price=1_800_000).state(3, 2) is LabelState.UNLABELLED


def test_same_versions_is_current() -> None:
    assert _label().state(3, 2) is LabelState.CURRENT


def test_changed_preference_makes_it_stale() -> None:
    """fit 评的是「多符合**当时的**我」。调了预算之后，旧评分未必还成立。"""
    assert _label().state(4, 2) is LabelState.STALE


def test_changed_criteria_makes_it_stale() -> None:
    """改一条准则或重排优先级会移动所有 fit_score —— 同样让旧标签需要复核。"""
    assert _label().state(3, 3) is LabelState.STALE


def test_a_label_from_before_versions_were_recorded_is_stale() -> None:
    """历史行的两个版本号是 NULL。判成 `CURRENT` 会让一批来历不明的标签
    静默地参与指标 —— 宁可要求复核一次。"""
    assert _label(preference_version=None, criterion_set_version=None).state(3, 2) is (
        LabelState.STALE
    )


@pytest.mark.parametrize("bad", [0, 11, -1])
def test_fit_out_of_range_is_rejected(bad: int) -> None:
    """越界的分会静默改变 Spearman 的秩和 precision 的分子。"""
    with pytest.raises(ValueError, match="fit"):
        _label(fit=bad)


def test_non_positive_sold_price_is_rejected() -> None:
    """0 会让溢价率变成 −100%，而那是一个看起来正常的数字。"""
    with pytest.raises(ValueError, match="sold_price"):
        _label(sold_price=0)


# ══════════════════════════════════════════ 两个来源，谁算数


def test_the_collected_price_outranks_the_typed_one() -> None:
    """页面上那个数是**成交价本身**；人手填的来自记忆或转述。

    记错一位不会有任何东西发现 —— 它会一路变成 `realised_premium` 的分子，
    而那是 value 轴唯一的地面真相。
    """
    assert resolved_sold_price(1_785_000, 1_700_000) == 1_785_000


def test_the_typed_one_covers_what_collection_cannot_reach() -> None:
    """价格从不公布（EOI、私下成交），或你从别处得知 —— 人工那一档没有被作废。"""
    assert resolved_sold_price(None, 1_700_000) == 1_700_000


def test_neither_source_is_awaiting_price_not_verified() -> None:
    """两者都没有 ⇒ 已售但没有价 ⇒ 唯一要人动一下的那一档。"""
    price = resolved_sold_price(None, None)
    assert price is None
    assert value_state("sold", price) is ValueState.AWAITING_PRICE


def test_a_collected_price_alone_verifies_the_score() -> None:
    """**这一条是整件事的意义**：不用你输入任何东西，再访问一次那个页面，
    这条分数就从「推测」变成「被市场裁决过」。"""
    assert value_state("sold", resolved_sold_price(1_785_000, None)) is ValueState.VERIFIED
