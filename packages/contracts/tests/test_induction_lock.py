"""主题提案的那道锁。design.md §5.5。

锁住的是**证据不足时不许给建议**，与 `QualityReview` 上「`insufficient_data` 不许带
`proposed_change`」是同一条：一次基于单条随口评论的提案，读起来与一条真正的洞察
毫无区别，而它会以「系统学到的东西」的姿态出现在准则页顶部，被接受、被保存，
从此参与每一套房源的打分。

这里还钉住两件容易在重构里悄悄丢掉的事：次数由代码数，忽略键把方向算进去。
"""

from __future__ import annotations

import pytest
from bluebower_contracts import (
    MIN_OCCURRENCES,
    CriterionProposal,
    FeedbackVerdict,
    InducedTheme,
    SemanticCriterion,
    ThemeProposal,
    dismissal_key,
)
from pydantic import ValidationError


def _theme(*quotes: str, key: str = "small_land", verdict: str = "skipped") -> InducedTheme:
    return InducedTheme(
        theme_key=key,
        theme="Land size too small",
        verdict=FeedbackVerdict(verdict),
        quotes=list(quotes),
    )


def _criterion() -> CriterionProposal:
    return CriterionProposal(
        original_text="Land size too small",
        criterion=SemanticCriterion(key="land_feel", label="Feels spacious", description="x"),
    )


# ══════════════════════════════════════════ 次数由代码数


def test_occurrences_counts_quotes_rather_than_trusting_a_number() -> None:
    """**没有让模型报数字的字段。** 那个数决定 `MIN_OCCURRENCES` 那道锁开不开，
    让模型自己报等于让它自己决定要不要被约束。"""
    assert _theme("a", "b", "c").occurrences == 3


def test_a_theme_needs_at_least_one_quote() -> None:
    """没有原话的主题只剩模型的转述 —— 卡片上那句「你说过三次」就没有依据了。"""
    with pytest.raises(ValidationError):
        _theme()


# ══════════════════════════════════════════ 本文件最重要的一条


def test_a_theme_said_twice_may_not_carry_a_proposal() -> None:
    with pytest.raises(ValidationError, match="must not carry a proposal"):
        ThemeProposal(theme=_theme("地太小了", "地太小"), proposal=_criterion())


def test_the_threshold_is_exactly_min_occurrences() -> None:
    """边界写死一次 —— 把 3 改成 4 时这条测试必须一起改，那正是要的效果。"""
    assert MIN_OCCURRENCES == 3
    ThemeProposal(theme=_theme("a", "b", "c"), proposal=_criterion())


def test_a_thin_theme_is_still_returned_just_without_a_proposal() -> None:
    """不够格的主题**留在列表里**：界面要能区分「你还没说够」和「归纳不出主题」，
    前者只需要再写一条理由，后者说明这条路对这个人不奏效。"""
    proposal = ThemeProposal(theme=_theme("地太小了"))
    assert proposal.proposal is None
    assert not proposal.actionable


def test_a_rejection_is_a_proposal_not_an_absence() -> None:
    """模型说「这条判不了」与「次数不够所以没去问」在界面上是两张不同的卡。"""
    proposal = ThemeProposal(
        theme=_theme("a", "b", "c"),
        proposal=CriterionProposal(
            original_text="near a powerline", rejection_reason="no alignable public data"
        ),
    )
    assert proposal.proposal is not None
    assert not proposal.actionable, "带拒绝理由的提案没有可以点的按钮"


# ══════════════════════════════════════════ 忽略键


def test_dismissal_key_carries_the_direction() -> None:
    """喜欢和跳过里各有一条「土地面积」时，忽略负向那条不该连带消掉正向那条 ——
    它们指向的动作根本不同（加门槛 vs 补一个缺失的维度）。"""
    liked = _theme("a", key="land_size", verdict="liked")
    skipped = _theme("a", key="land_size", verdict="skipped")
    assert dismissal_key(liked) != dismissal_key(skipped)


def test_dismissal_key_normalises_what_the_model_wrote() -> None:
    """`theme_key` 由模型生成，大小写与连字符会飘。飘一次的后果是「点了忽略，
    刷新之后它又回来了」—— 没有报错，只是那个按钮看起来失灵。"""
    assert dismissal_key(_theme("a", key="Small-Land ")) == dismissal_key(_theme("a"))
