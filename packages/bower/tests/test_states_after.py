"""发出去之后要记什么。design.md §5.1 / §5.2。

**这一层此前完全不存在**，而 `decide()` 的三条判据全都读它写的那张表：安静期、
「分数较上次提高 +10」、「上次通知后降价」。没人写 → 判据永远读到 None →
每一轮都判「第一次越线」→ 同一套房子天天出现，而系统看起来完全正常。
实测库里那张表是 0 行，也就是说去重从来没有真正生效过。

所以这里锁三件事：记谁、不记谁、记什么。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from bluebower_bower import (
    Candidate,
    DigestConfig,
    Section,
    build,
    decide,
    states_after,
)

NOW = datetime(2026, 8, 17, 9, 0, tzinfo=UTC)
RUBRIC = "rubric-abc123"


def _candidate(listing_id: str, **overrides: object) -> Candidate:
    kwargs: dict[str, object] = {
        "listing_id": listing_id,
        "fit_score": 88.0,
        "value_score": 80.0,
        "rubric_version": RUBRIC,
        "criterion_set_version": 2,
    }
    kwargs.update(overrides)
    return Candidate(**kwargs)  # type: ignore[arg-type]


def _digest(*candidates: Candidate, first_seen: set[str] | None = None):
    """`first_seen` 是**新上架房源的 id 集合**，不是「首次见到的时间」——
    传 dict 进去 `in` 查的是键，于是每一条都会被判成新上架。"""
    config = DigestConfig()
    decided = [(c, decide(c, None, NOW, config)) for c in candidates]
    return build(decided, NOW, config, watched=set(), first_seen=first_seen or set())


# ══════════════════════════════════════════ 记谁


def test_everything_that_reached_the_email_is_recorded() -> None:
    digest = _digest(_candidate("a"), _candidate("b"))

    states = states_after(digest)

    assert {s.listing_id for s in states} == {"a", "b"}
    assert all(s.last_notified_at == NOW for s in states)


def test_suppressed_candidates_are_not_recorded() -> None:
    """**最重要的一条。** 没被告知的房源记成「已通知」，等于让安静期从一次
    没发生过的通知开始算 —— 把它静默埋掉 7 天。"""
    low = _candidate("too-low", fit_score=10.0, value_score=10.0)
    digest = _digest(_candidate("good"), low)

    assert any(listing_id == "too-low" for listing_id, _ in digest.suppressed)
    assert {s.listing_id for s in states_after(digest)} == {"good"}


def test_the_long_tail_counts_as_notified() -> None:
    """一行摘要也是「我提过它了」。不记的话它每天都是「第一次越线」——
    而长尾区存在的全部理由就是让这些房子不再反复占版面。"""
    # 不在 first_seen 集合里 = 不是新上架 ⇒ 落进长尾区（一行摘要）
    digest = _digest(_candidate("stale-but-good"))

    assert digest.sections.get(Section.STILL_HERE), "这条应当落进长尾区"
    assert [s.listing_id for s in states_after(digest)] == ["stale-but-good"]


def test_an_empty_digest_records_nothing() -> None:
    assert states_after(_digest()) == []


# ══════════════════════════════════════════ 记什么


def test_both_version_numbers_are_pinned() -> None:
    """`rubric_version` 只解释得了 value_score；fit 由准则算出。少了
    `criterion_set_version`，一次准则重排会让所有 fit 平移，然后被
    `scores_comparable` 读成「几十套房子同时变好了 +12 分」。"""
    [state] = states_after(_digest(_candidate("a", fit_score=91.5, value_score=77.5)))

    assert state.last_notified_rubric_version == RUBRIC
    assert state.last_notified_criterion_set_version == 2
    assert state.last_notified_fit == 91.5
    assert state.last_notified_value == 77.5


def test_the_reason_is_carried_so_a_new_reason_can_retrigger() -> None:
    """§5.1 的触发条件之一是「触发了新的理由类别」—— 上次因为越阈值提的，
    这次因为降价提，即使在安静期内也该重提。没有这一列，那条判据无从比较。"""
    [state] = states_after(_digest(_candidate("a")))

    assert state.last_notified_reason is not None


def test_recorded_state_closes_the_quiet_period_next_round() -> None:
    """端到端的那半：把 `states_after` 的产物喂回 `decide()`，同一套房源在
    安静期内不该再被通知。这条测试是这个模块存在意义的直接断言。"""
    candidate = _candidate("a")
    [state] = states_after(_digest(candidate))

    tomorrow = decide(candidate, state, NOW + timedelta(days=1), DigestConfig())
    after_quiet = decide(candidate, state, NOW + timedelta(days=8), DigestConfig())

    assert not tomorrow.notify, "第二天不该再提"
    assert "quiet" in tomorrow.detail.lower() or "days ago" in tomorrow.detail.lower()
    assert not after_quiet.notify, "安静期过了，但分数没变化 —— 仍然不该提"
