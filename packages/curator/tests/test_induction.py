"""主题归纳里不问模型、以及不信模型的那两半。design.md §5.5。

归纳本身（哪几句在说同一件事）只能由模型判断，测不了。能测、而且**必须**测的是
包在它外面的两道锁：

  调用前   证据不足时一分钱都不该花
  调用后   模型转述出来的「原话」不能当成原话展示

第二道挡的是这条路最隐蔽的失败：卡片上出现一句用户从没说过的话，而它看起来
完全像是用户说的 —— 提案的全部说服力（「你说过三次」）在那一刻变成伪造的。
"""

from __future__ import annotations

import pytest
from bluebower_contracts import FeedbackNote, FeedbackVerdict, InducedTheme
from bluebower_curator import induce_themes, insufficient_feedback, verified


def _note(reason: str, verdict: str = "skipped") -> FeedbackNote:
    return FeedbackNote(
        listing_id="L1",
        verdict=FeedbackVerdict(verdict),
        reason=reason,
        created_at="2026-08-24T00:00:00+00:00",
    )


def _theme(*quotes: str) -> InducedTheme:
    return InducedTheme(
        theme_key="small_land",
        theme="Land too small",
        verdict=FeedbackVerdict.SKIPPED,
        quotes=list(quotes),
    )


class _ExplodingClient:
    """任何一次调用都是测试失败。**比断言调用次数更直接** —— 这条路径的要求是
    「不发生」，而不是「发生了零次」。"""

    async def parse(self, **kwargs: object) -> object:  # pragma: no cover - 不该被调到
        raise AssertionError("证据不足时不该调模型")


# ══════════════════════════════════════════ 调用前


def test_two_notes_cannot_reach_the_threshold_so_nothing_is_called() -> None:
    """门槛是从 `MIN_OCCURRENCES` 推出来的，不是拍脑袋定的：手上总共两条理由时，
    无论模型归纳出什么，契约层的锁都会把提案全部拦下 —— 那次调用的产物必然是
    一份什么都不能点的卡片。"""
    assert insufficient_feedback([_note("地太小了"), _note("房龄太老了")])


def test_three_notes_are_enough_to_ask() -> None:
    assert not insufficient_feedback([_note("a"), _note("b"), _note("c")])


@pytest.mark.asyncio
async def test_induce_returns_empty_without_touching_the_client() -> None:
    themes = await induce_themes([_note("地太小了")], client=_ExplodingClient())  # type: ignore[arg-type]
    assert themes == []


# ══════════════════════════════════════════ 调用后


def test_a_paraphrase_presented_as_a_quote_is_dropped() -> None:
    notes = [_note("地太小了"), _note("房龄太老了"), _note("离公司太远")]
    kept = verified([_theme("地太小了", "对房子的基本条件不满意")], notes)

    assert len(kept) == 1
    assert kept[0].quotes == ["地太小了"]
    assert kept[0].occurrences == 1, "次数跟着被剔掉的原话一起降下来"


def test_a_theme_built_entirely_on_paraphrase_is_discarded() -> None:
    """quotes 全被剔掉意味着这条主题的依据完全来自模型的转述。
    留一条 count 更小的版本没有意义 —— 它已经没有依据了。"""
    assert verified([_theme("买家似乎更看重土地")], [_note("地太小了")]) == []


def test_only_whitespace_is_normalised_before_comparing() -> None:
    """**不做大小写折叠、不去标点。** 那些会让「改写得很像」也通过，而这道锁
    挡的正是改写。宁可误杀一条多复制了一个句号的主题。"""
    notes = [_note("地太小了")]
    assert verified([_theme("  地太小了 ")], notes)[0].quotes == ["  地太小了 "]
    assert verified([_theme("地太小了。")], notes) == []


def test_a_fragment_of_a_multi_topic_note_counts() -> None:
    """一条理由常常同时在说三件事，而模型很自然地只引与本主题相关的那一段。

    要求逐字等于**整条**理由会把这种引用全判成伪造 —— 实测下来「装修」这条
    被说过三次的主题会因此塌成一次，而它恰恰是这个功能最该抓到的东西。
    """
    notes = [
        _note("非常好的位置，好看的装修，土地面积也够", "liked"),
        _note("装修合适", "liked"),
        _note("装修好看，土地面积合适", "liked"),
    ]
    kept = verified([_theme("好看的装修", "装修合适", "装修好看")], notes)

    assert kept[0].occurrences == 3, "三条不同的理由，三次"


def test_one_note_cannot_back_a_theme_three_times() -> None:
    """从同一句话里切出三段就成了「你说过三次」—— 而它只被说过一次。"""
    notes = [_note("非常好的位置，好看的装修，土地面积也够", "liked")]
    kept = verified([_theme("好看的装修", "装修", "非常好的位置")], notes)

    assert kept[0].occurrences == 1
