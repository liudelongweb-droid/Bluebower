"""通知判定。见 `bluebower_bower.rules`。design.md §5.1。

这一层错一点的后果是两种，都不会报错：**每天一封重复的邮件**（然后收件人学会
忽略它），或者**漏掉真正的变化**。两种都只能靠把判据完整测过来防住，而能测的
前提是判定不碰数据库 —— 这正是 `decide` 被写成纯函数、`now` 由调用方传的理由。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from bluebower_bower import Candidate, DigestConfig, decide, is_urgent, price_drop_pct
from bluebower_contracts import NotificationState

pytestmark = pytest.mark.smoke

NOW = datetime(2026, 8, 16, 9, 0, tzinfo=UTC)
RUBRIC = "sha256:v1"


def _candidate(**overrides: object) -> Candidate:
    kwargs: dict[str, object] = {
        "listing_id": "rea-1",
        "fit_score": 82.0,
        "value_score": 60.0,
        "rubric_version": RUBRIC,
        "criterion_set_version": 2,
    }
    kwargs.update(overrides)
    return Candidate(**kwargs)  # type: ignore[arg-type]


def _state(**overrides: object) -> NotificationState:
    kwargs: dict[str, object] = {
        "listing_id": "rea-1",
        "last_notified_at": NOW - timedelta(days=30),
        "last_notified_fit": 80.0,
        "last_notified_value": 58.0,
        "last_notified_reason": "high_fit",
        "last_notified_rubric_version": RUBRIC,
        "last_notified_criterion_set_version": 2,
    }
    kwargs.update(overrides)
    return NotificationState.model_validate(kwargs)


# ══════════════════════════════════════════ 阈值：两轴独立


def test_below_both_thresholds_is_not_notified() -> None:
    decision = decide(_candidate(fit_score=40.0, value_score=40.0), None, NOW)
    assert not decision.notify
    assert "below the" in decision.detail


def test_either_axis_alone_qualifies() -> None:
    """§5.1：通知条件是 `fit ≥ A` **或** `value ≥ B`。

    一套「完美符合但挂高了」和一套「一般但很划算」是两种不同的通知 ——
    要求两轴同时过线会把后者永远埋掉。
    """
    assert decide(_candidate(fit_score=90.0, value_score=10.0), None, NOW).reason == "high_fit"
    assert decide(_candidate(fit_score=10.0, value_score=90.0), None, NOW).reason == "good_value"


def test_first_time_over_the_line_is_notified() -> None:
    decision = decide(_candidate(), None, NOW)
    assert decision.notify
    assert "first time" in decision.detail


# ══════════════════════════════════════════ 安静期


def test_quiet_period_suppresses_a_repeat() -> None:
    """同房源 7 天内最多一次 —— 存量重评洪水的最后一道闸。"""
    decision = decide(_candidate(), _state(last_notified_at=NOW - timedelta(days=2)), NOW)
    assert not decision.notify
    assert "quiet for another" in decision.detail


def test_quiet_period_is_per_listing_not_per_reason() -> None:
    """按房源计，不按理由类别计。

    按类别计的话，一套房源可以在同一周里因为高 fit、变划算、降价、拍卖临近
    发四封 —— 而收件人看到的是同一套房子被推销了四次。
    """
    fresh = _state(last_notified_at=NOW - timedelta(days=1), last_notified_reason="good_value")
    assert not decide(_candidate(fit_score=95.0), fresh, NOW).notify


def test_urgent_auction_overrides_the_quiet_period() -> None:
    """**唯一一处例外。** 它本来就罕见（85 分 + 五天内拍卖 + 没看过），
    而错过一次拍卖是不可逆的。"""
    decision = decide(
        _candidate(fit_score=92.0, auction_date=NOW + timedelta(days=2)),
        _state(last_notified_at=NOW - timedelta(hours=6)),
        NOW,
    )
    assert decision.notify
    assert decision.reason == "urgent_auction"


# ══════════════════════════════════════════ 安静期之后：变了什么


def test_nothing_changed_is_not_notified() -> None:
    """够格 ≠ 值得再说一次。这条是「每天一封重复邮件」的唯一防线。"""
    decision = decide(_candidate(fit_score=80.5), _state(), NOW)
    assert not decision.notify
    assert "nothing material changed" in decision.detail


def test_a_material_score_gain_is_notified() -> None:
    decision = decide(_candidate(fit_score=95.0), _state(), NOW)
    assert decision.notify
    assert "up 15 points" in decision.detail


def test_a_small_gain_is_noise_not_news() -> None:
    """模型重跑的抖动通常在 ±5 以内。门槛设细会让噪音变成通知。"""
    assert not decide(_candidate(fit_score=88.0), _state(), NOW).notify


def test_a_price_drop_is_notified() -> None:
    decision = decide(
        _candidate(asking_price=1_900_000, previous_asking_price=2_000_000), _state(), NOW
    )
    assert decision.notify
    assert decision.reason == "price_drop"
    assert "down 5.0%" in decision.detail


def test_a_token_price_move_is_not_a_drop() -> None:
    """中介的试探性调价通常小于 3%，真正的让步大于 3%。"""
    assert not decide(
        _candidate(asking_price=1_980_000, previous_asking_price=2_000_000), _state(), NOW
    ).notify


def test_a_new_reason_category_is_news() -> None:
    """原本因为「符合你」通知，现在它也变划算了 —— 这是关于房子的新信息，
    不是同一件事说第二遍。"""
    decision = decide(
        _candidate(fit_score=10.0, value_score=90.0),
        _state(last_notified_reason="high_fit"),
        NOW,
    )
    assert decision.notify
    assert decision.reason == "good_value"


# ══════════════════════════════════════════ ⚠️ 跨版本比较


def test_a_rubric_change_disables_the_gain_test_but_not_the_others() -> None:
    """换 rubric 之后所有分数整体平移，「比上次高 10 分」变成一句关于 rubric
    的陈述，而不是关于房子的。

    ⚠️ 关键是**只停用这一条**：把它当成「没通知过」会让换一次 rubric 就发出
    一封几百行的邮件，而房子一套都没变。
    """
    old_rubric = _state(last_notified_rubric_version="sha256:v0")
    # 分数涨了 15，但不可比 —— 不通知
    assert not decide(_candidate(fit_score=95.0), old_rubric, NOW).notify
    # 降价仍然照常触发
    assert decide(
        _candidate(asking_price=1_900_000, previous_asking_price=2_000_000), old_rubric, NOW
    ).notify


def test_a_criteria_change_disables_it_too() -> None:
    """`rubric_version` 只解释得了 value_score。**fit 由准则算出** ——
    重排一次优先级会让所有 fit 平移，少了这一条就会被读成「几十套同时变好了」。
    """
    decision = decide(
        _candidate(fit_score=95.0), _state(last_notified_criterion_set_version=1), NOW
    )
    assert not decision.notify
    assert "does not apply across versions" in decision.detail


# ══════════════════════════════════════════ 紧迫层


def test_urgent_needs_all_three_conditions() -> None:
    """分数够高、拍卖临近、**你还没看过** —— 缺一不可。"""
    config = DigestConfig()
    base = {"fit_score": 92.0, "auction_date": NOW + timedelta(days=2)}
    assert is_urgent(_candidate(**base), NOW, config)
    assert not is_urgent(_candidate(**base, reviewed=True), NOW, config)
    assert not is_urgent(_candidate(**{**base, "fit_score": 80.0}), NOW, config)
    assert not is_urgent(_candidate(auction_date=None, fit_score=92.0), NOW, config)


def test_a_distant_auction_is_not_urgent() -> None:
    """五天是提前量的下限（要来得及安排 inspection），不是「有拍卖就提醒」。"""
    assert not is_urgent(
        _candidate(fit_score=92.0, auction_date=NOW + timedelta(days=20)), NOW, DigestConfig()
    )


def test_a_past_auction_is_not_urgent() -> None:
    """已经结束的拍卖不构成紧迫，只构成一条过期数据。"""
    assert not is_urgent(
        _candidate(fit_score=92.0, auction_date=NOW - timedelta(days=1)), NOW, DigestConfig()
    )


def test_a_reviewed_listing_stops_nagging() -> None:
    """你已经在看板上给过判断 —— 少了这个条件，同一套房子会在拍卖前每天提醒
    一次，而你早就决定不去了。"""
    assert not is_urgent(
        _candidate(fit_score=95.0, auction_date=NOW + timedelta(days=1), reviewed=True),
        NOW,
        DigestConfig(),
    )


# ══════════════════════════════════════════ 配置


def test_an_alert_threshold_below_the_digest_threshold_is_rejected() -> None:
    """即时提醒一旦和 digest 一样常见就失去意义（§5.2「罕见，门槛须高」）。

    在构造时拒绝，而不是等到某天发现每套房子都进了紧迫区。
    """
    with pytest.raises(ValueError, match="must sit above"):
        DigestConfig(fit_threshold=90.0, urgent_score=80.0)


def test_price_drop_needs_a_comparable_history() -> None:
    """没有上次通知时的价格就算不了降幅。**返回 None 而不是 0** ——
    0 会让「没有历史」变成「一分没降」，看起来一样但含义相反。"""
    assert price_drop_pct(_candidate(asking_price=1_000_000)) is None
    assert price_drop_pct(_candidate(previous_asking_price=1_000_000)) is None
    assert price_drop_pct(_candidate(asking_price=900_000, previous_asking_price=1_000_000)) == (
        pytest.approx(0.1)
    )
