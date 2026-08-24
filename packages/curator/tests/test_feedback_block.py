"""历史反馈进 prompt 的那一段。design.md §5.6，消融臂 `no_feedback_history`。

**这里守的是三种状态在 prompt 里说的是三句不同的话。**

「这一臂刻意没查」与「查了但没有相似的」在 prompt 里写成同一句，整张消融表就废了：
两臂之间的差异会被解释成「这个人恰好没有历史反馈」，而那正好是这次实验要测的东西。
一条测试挡住这件事的成本，比读一遍消融表再发现它的成本低得多。
"""

from __future__ import annotations

from typing import cast

from bluebower_contracts import CandidateState, FeedbackEcho, FeedbackVerdict
from bluebower_curator.valuation import feedback_block


def _state(**fields: object) -> CandidateState:
    """只塞这一段 prompt 用得到的键。

    `CandidateState` 是 `total=False` 的 TypedDict，但它继承的 `CandidateInput`
    是 total=True —— 直接写字典字面量类型检查过不去。而这段代码本来就**只**读
    `feedback_echo`，补齐 listing / market / reuse 只会让测试更难读。
    """
    return cast("CandidateState", fields)


def _echo(reason: str, verdict: str = "skipped", similarity: float = 0.02) -> FeedbackEcho:
    return FeedbackEcho(
        listing_id="rea-1",
        address="57 Relowe Crescent, Mont Albert North",
        verdict=FeedbackVerdict(verdict),
        reason=reason,
        similarity=similarity,
    )


def test_the_arm_that_did_not_retrieve_says_so() -> None:
    """键不存在 = `no_feedback_history`。"""
    text = feedback_block(_state())
    assert "no_feedback_history" in text


def test_retrieved_nothing_is_a_different_sentence() -> None:
    """查了、没结果。与上面那句必须不同 —— 否则消融表上的差异归因不了。"""
    empty = feedback_block(_state(feedback_echo=[]))
    not_retrieved = feedback_block(_state())

    assert empty != not_retrieved
    assert "no_feedback_history" not in empty


def test_the_buyers_own_words_go_in_unchanged() -> None:
    """原话进 prompt，**不翻译**（见 `bluebower_contracts.history` 的语言那一段）——
    「他到底怎么说的」正是这条上下文的全部价值。"""
    text = feedback_block(_state(feedback_echo=[_echo("地太小了")]))
    assert "地太小了" in text


def test_both_directions_are_retrieved_and_labelled() -> None:
    """§5.6 要的是两个方向：命中过去拒绝的理由，也命中过去喜欢的理由。"""
    text = feedback_block(_state(feedback_echo=[_echo("地太小了"), _echo("装修好看", "liked")]))
    assert "they skipped it" in text
    assert "they liked it" in text


def test_the_similarity_score_travels_with_the_quote() -> None:
    """分数是这条上下文的置信度。实测基线分普遍在 0.006–0.03，排名近乎平的 ——
    不把这个数摆出来，模型会以为这是「系统挑出的最相似的一套」。"""
    text = feedback_block(_state(feedback_echo=[_echo("地太小了", similarity=0.0123)]))
    assert "0.012" in text
    assert "weak match" in text, "prompt 必须明说这是弱信号"
