"""模型输出的合理性校验。见 `bluebower_contracts.rationale`。

这一层是为一个**已经发生过**的失败写的：27 Rob Roy Road 落库时带着
`value_score=0.0` 与 `value_rationale="placeholder"`，穿过了每一层校验，
在看板上排在第一位。下面的第一条测试就是那一行。

⚠️ 误报比漏报更贵：一次误报会把一个本来评好的候选打成 FAILED，并多付一次
Opus 的重试钱。所以「什么该放过」的测试与「什么该拦下」的一样多。
"""

from __future__ import annotations

import pytest
from bluebower_contracts import (
    SemanticVerdict,
    ValuationJudgement,
    Verdict,
    rationale_complaint,
    score_rationale_complaint,
)
from pydantic import ValidationError

GOOD_FIT = (
    "Land and commute both clear their thresholds comfortably; the school zone "
    "criterion is what drags this one down."
)
GOOD_VALUE = (
    "Asking sits 11% under the Balwyn North house median and the four-quarter "
    "trend is flat, with nothing in the research to explain the discount."
)


# ══════════════════════════════════════════ 该拦下的


def test_the_original_bad_row_is_rejected() -> None:
    """`value_score=0.0` + `value_rationale="placeholder"`。这一整套曾经落了库。"""
    with pytest.raises(ValidationError) as caught:
        ValuationJudgement(
            fit_rationale=GOOD_FIT,
            value_score=0.0,
            value_rationale="placeholder",
        )
    assert "value_rationale" in str(caught.value)


@pytest.mark.parametrize(
    "text",
    ["placeholder", "N/A", "n/a.", "TBD", "None", "  unknown  ", "see above", "-", ""],
)
def test_placeholder_words_are_rejected(text: str) -> None:
    """归一化后整段等于占位词。大小写、标点、空白都不该成为绕过的方式。"""
    assert rationale_complaint("value_rationale", text) is not None


def test_padded_placeholder_text_is_rejected() -> None:
    """长度下限单独是拦不住的 —— 占位文本可以很长。

    这正是 `PLACEHOLDER_FRAGMENTS` 与长度检查分开的理由：一个管「太短」，
    一个管「够长但仍是模板」。
    """
    padded = "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor."
    assert len(padded) > 40
    assert rationale_complaint("value_rationale", padded) is not None


def test_generic_one_liner_is_rejected() -> None:
    """ "Good value." 结构合法、不是占位词，但它对任何房源都成立。

    拦它的是长度下限 —— 说不出具体证据的理由必然短，这是这条判据成立的原因。
    """
    assert rationale_complaint("value_rationale", "Good value.") is not None


def test_extreme_scores_demand_a_longer_reason() -> None:
    """0 分与 100 分是这套 rubric 里最强的断言，正好也是模型放弃时的落点。

    同一段文字在 55 分下通过、在 0 分下不通过 —— 这条测试锁的就是这个差别，
    没有它，`score_rationale_complaint` 退化成 `rationale_complaint` 而不会被发现。
    """
    borderline = "Asking is above the suburb median for this property type."
    assert 40 <= len(borderline) < 80
    assert score_rationale_complaint("value_rationale", borderline, 55.0) is None
    assert score_rationale_complaint("value_rationale", borderline, 0.0) is not None
    assert score_rationale_complaint("value_rationale", borderline, 100.0) is not None


def test_fit_rationale_is_checked_too() -> None:
    """两条理由都会展示在看板上，只校验其中一条等于漏掉一半。"""
    with pytest.raises(ValidationError):
        ValuationJudgement(
            fit_rationale="n/a",
            value_score=62.0,
            value_rationale=GOOD_VALUE,
        )


def test_semantic_verdict_evidence_is_checked() -> None:
    """模型判定的证据会进 `fit_rationale` 与看板，"yes" 不构成证据。"""
    with pytest.raises(ValidationError):
        SemanticVerdict(criterion_key="renovated", verdict=Verdict.SATISFIED, evidence="yes")


# ══════════════════════════════════════════ 该放过的


def test_a_normal_judgement_passes() -> None:
    judgement = ValuationJudgement(
        fit_rationale=GOOD_FIT,
        value_score=71.5,
        value_rationale=GOOD_VALUE,
    )
    assert judgement.value_score == 71.5


def test_a_reason_starting_with_none_is_not_a_placeholder() -> None:
    """`PLACEHOLDER_TEXTS` 刻意只做整段相等匹配，不做前缀匹配。

    "None of the comparable sales…" 是一句完全正常的估值理由，而 "none"
    在占位词表里 —— 前缀匹配会把它误杀。
    """
    text = (
        "None of the comparable sales in the last two quarters support this "
        "asking price; the closest one sold 8% lower with a larger block."
    )
    assert rationale_complaint("value_rationale", text) is None


def test_extreme_score_passes_with_a_specific_reason() -> None:
    """极端分不是被禁止的，只是要求把理由说清楚。

    这条测试防的是过度收紧：一套真的很划算的房子必须能拿到接近 100 分。
    """
    text = (
        "Asking is 24% under the suburb median because the estate is selling to "
        "settle a deceased estate before the end of the financial year; the "
        "building inspection in the research found no structural issues."
    )
    assert len(text) >= 80
    assert score_rationale_complaint("value_rationale", text, 96.0) is None


def test_short_evidence_for_unknown_passes() -> None:
    """ "not mentioned in the description" 是 `UNKNOWN` 的**正确**答案。

    证据的门槛（`MIN_EVIDENCE_CHARS`）比理由低得多正是为了这一类：逼模型
    把「描述里没提」写长只会得到编造的细节。
    """
    verdict = SemanticVerdict(
        criterion_key="renovated",
        verdict=Verdict.UNKNOWN,
        evidence="not mentioned in the description",
    )
    assert verdict.verdict is Verdict.UNKNOWN


def test_complaint_names_the_field_and_the_problem() -> None:
    """投诉会原样进重试请求。"invalid" 换不来一个更好的第二次尝试。"""
    complaint = rationale_complaint("value_rationale", "placeholder")
    assert complaint is not None
    assert "value_rationale" in complaint
    assert "placeholder" in complaint


def test_complaints_are_reported_together() -> None:
    """两条理由都废时要一次说完 —— 逐条重试要付两次 Opus 的钱。"""
    with pytest.raises(ValidationError) as caught:
        ValuationJudgement(fit_rationale="n/a", value_score=50.0, value_rationale="tbd")
    message = str(caught.value)
    assert "fit_rationale" in message
    assert "value_rationale" in message
