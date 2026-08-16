"""digest 分区、上限、长尾兜底。见 `bluebower_bower.digest`。design.md §5.2。

这一层的失败方式不会报错，只会让邮件变得没人看：一封三百行的、或者同一套房子
在两个区各出现一次的。所以这里测的全是「结构上不该发生的事」。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from bluebower_bower import (
    Candidate,
    DigestConfig,
    NotifyDecision,
    Section,
    build,
    render_html,
    render_text,
)

pytestmark = pytest.mark.smoke

NOW = datetime(2026, 8, 16, 9, 0, tzinfo=UTC)


def _c(listing_id: str, fit: float = 80.0, **overrides: object) -> Candidate:
    kwargs: dict[str, object] = {
        "listing_id": listing_id,
        "fit_score": fit,
        "value_score": 60.0,
        "rubric_version": "sha256:v1",
        "criterion_set_version": 2,
        "asking_price": 1_800_000,
    }
    kwargs.update(overrides)
    return Candidate(**kwargs)  # type: ignore[arg-type]


def _yes(reason: str = "high_fit", detail: str = "because") -> NotifyDecision:
    return NotifyDecision(True, reason, detail)  # type: ignore[arg-type]


def _no(detail: str = "quiet") -> NotifyDecision:
    return NotifyDecision(False, detail=detail)


# ══════════════════════════════════════════ 分区


def test_a_listing_lands_in_exactly_one_section() -> None:
    """**重复出现比漏掉更糟**：同一套房子在「新上架」和「仍在市场」各占一行，
    读的人会以为是两套，而这封邮件的全部价值在于「这几套值得看」。"""
    digest = build([(_c("a"), _yes())], NOW, first_seen={"a"})
    assert digest.total() == 1
    assert sum(len(v) for v in digest.sections.values()) == 1


def test_section_priority_urgent_beats_everything() -> None:
    urgent = _c("a", fit=95.0, auction_date=NOW + timedelta(days=2))
    digest = build([(urgent, _yes("urgent_auction"))], NOW, watched={"a"}, first_seen={"a"})
    assert list(digest.sections) == [Section.URGENT]


def test_watchlist_beats_new() -> None:
    """你显式关注过的东西，比系统觉得新鲜的东西更该先看到。"""
    digest = build([(_c("a"), _yes())], NOW, watched={"a"}, first_seen={"a"})
    assert list(digest.sections) == [Section.WATCHLIST]


def test_price_drop_beats_watchlist() -> None:
    digest = build([(_c("a"), _yes("price_drop"))], NOW, watched={"a"})
    assert list(digest.sections) == [Section.PRICE_DROP]


def test_an_old_listing_with_no_news_falls_to_the_tail() -> None:
    """挂了很久、没降价、也不是新上架 —— 一行摘要，持续留在视野里。"""
    digest = build([(_c("a"), _yes())], NOW)
    assert list(digest.sections) == [Section.STILL_HERE]
    assert digest.entries()[0].full is False


def test_suppressed_listings_are_recorded_not_dropped() -> None:
    """「今天为什么没提这套」是调 digest 时问得最多的问题。没有这份记录，
    答案只能靠重跑一遍判定去猜。"""
    digest = build([(_c("a"), _no("still in the quiet period"))], NOW)
    assert digest.is_empty()
    assert digest.suppressed == [("a", "still in the quiet period")]


# ══════════════════════════════════════════ 上限与长尾


def test_the_surfaced_section_is_capped() -> None:
    """§5.2：偏好放宽后可能有数百套首次越线，不设上限整封邮件就不可用。"""
    decided = [(_c(f"L{i}", fit=100 - i, surfaced_by_pref_change=True), _yes()) for i in range(47)]
    digest = build(decided, NOW, DigestConfig())

    assert len(digest.sections[Section.SURFACED]) == 10
    assert digest.overflow == 37


def test_the_overflow_spills_into_the_tail_rather_than_vanishing() -> None:
    """**丢掉会让「有 47 套第一次符合」这条信息消失**，而那恰恰是用户改完偏好
    之后最想知道的事。落进一行摘要区则两全。"""
    decided = [(_c(f"L{i}", fit=100 - i, surfaced_by_pref_change=True), _yes()) for i in range(47)]
    digest = build(decided, NOW, DigestConfig())

    assert digest.total() == 47  # 一条都没丢
    assert len(digest.sections[Section.STILL_HERE]) == 37


def test_spilled_entries_render_as_one_liners() -> None:
    """换 section 标记，否则它们会以完整卡片的形式渲染在长尾区里 ——
    那样上限就白设了。"""
    decided = [(_c(f"L{i}", fit=100 - i, surfaced_by_pref_change=True), _yes()) for i in range(15)]
    digest = build(decided, NOW, DigestConfig())
    assert all(not e.full for e in digest.sections[Section.STILL_HERE])


def test_the_cap_keeps_the_best_by_fit() -> None:
    decided = [(_c(f"L{i}", fit=50.0 + i, surfaced_by_pref_change=True), _yes()) for i in range(20)]
    digest = build(decided, NOW, DigestConfig())
    kept = [e.candidate.fit_score for e in digest.sections[Section.SURFACED]]
    assert kept == sorted(kept, reverse=True)
    assert min(kept) > max(e.candidate.fit_score for e in digest.sections[Section.STILL_HERE])


def test_the_cap_only_applies_to_the_surfaced_section() -> None:
    """全局限制条数会让「今天有什么新东西」被一堆存量挤掉 —— 而新上架恰恰是
    最有时效性的一区。"""
    decided = [(_c(f"L{i}", fit=100 - i), _yes()) for i in range(30)]
    digest = build(decided, NOW, DigestConfig(), first_seen={f"L{i}" for i in range(30)})
    assert len(digest.sections[Section.NEW]) == 30
    assert digest.overflow == 0


# ══════════════════════════════════════════ 区内排序


def test_urgent_sorts_by_auction_date_not_score() -> None:
    """那一区的意义全在时间上。分数最高但下周才拍的房子排在明天就拍的前面
    是帮倒忙。"""
    soon = _c("soon", fit=86.0, auction_date=NOW + timedelta(days=1))
    later = _c("later", fit=99.0, auction_date=NOW + timedelta(days=4))
    digest = build([(later, _yes("urgent_auction")), (soon, _yes("urgent_auction"))], NOW)
    assert [e.candidate.listing_id for e in digest.sections[Section.URGENT]] == ["soon", "later"]


def test_other_sections_sort_by_fit() -> None:
    decided = [(_c("low", fit=76.0), _yes()), (_c("high", fit=94.0), _yes())]
    digest = build(decided, NOW, first_seen={"low", "high"})
    assert [e.candidate.listing_id for e in digest.sections[Section.NEW]] == ["high", "low"]


# ══════════════════════════════════════════ 渲染


def test_an_empty_digest_renders_to_nothing() -> None:
    """一封「今天没有」的邮件每天来一封，比不来更快地训练收件人去忽略它。"""
    digest = build([(_c("a"), _no())], NOW)
    assert render_html(digest) == ""
    assert render_text(digest) == ""


def test_html_escapes_model_and_agent_text() -> None:
    """rationale 来自模型、描述来自中介文案，两者都可能含 `<` 与 `&`。
    不转义就是一封渲染错乱的邮件，最坏是一个注入面。"""
    digest = build(
        [(_c("a<script>"), _yes(detail="drop & <b>run</b>"))], NOW, first_seen={"a<script>"}
    )
    html = render_html(digest)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&amp;" in html


def test_the_overflow_count_is_shown() -> None:
    """上限是一个**产品决定**，不该让用户以为系统只找到了 10 套。"""
    decided = [(_c(f"L{i}", fit=100 - i, surfaced_by_pref_change=True), _yes()) for i in range(25)]
    digest = build(decided, NOW, DigestConfig())
    assert "15 more" in render_html(digest)
    assert "+15 more" in render_text(digest)


def test_every_full_entry_says_why_it_is_here() -> None:
    """每一条都要能回答「为什么这封邮件里有这套房子」，否则它就是垃圾邮件。"""
    digest = build([(_c("a"), _yes(detail="score is up 15 points"))], NOW, first_seen={"a"})
    assert "score is up 15 points" in render_html(digest)
