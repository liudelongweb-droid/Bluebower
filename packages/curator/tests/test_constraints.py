"""调研之后的硬约束复核。design.md §3.1.2。

这一层让「查出来不合格」第一次能改变**路径**而不只是分数。它的全部价值在两条守卫上：
一条「查出来违反了」与一条「猜它可能违反」在输出上完全一样 —— 同样的字段、同样过
schema、落库之后再也分不出来。所以两条守卫必须能单独验证，而模型调用本身不测
（那测的是模型）。

误报的代价**不对称**，这也是 prompt 里写明的：错报一条会让房源根本不进评分，
而漏报一条只是让它照常评分、红旗仍然显示在卡片上。所以守卫宁可严。
"""

from __future__ import annotations

from bluebower_contracts import (
    ConstraintBreach,
    ConstraintCheck,
    Finding,
    ResearchReport,
)
from bluebower_curator import accepted_breaches, breach_detail, report_text

CONSTRAINTS = ["fronts a main road", "no off-street parking"]


def _report(**overrides: object) -> ResearchReport:
    kwargs: dict[str, object] = {
        "listing_id": "rea-1",
        "findings": [
            Finding(
                claim="The property fronts Whitehorse Road, a six-lane arterial",
                source="https://vicroads.example/whitehorse",
                confidence="high",
            )
        ],
        "red_flags": ["heritage overlay HO214 applies to the facade"],
        "confidence": "high",
    }
    kwargs.update(overrides)
    return ResearchReport.model_validate(kwargs)


def _check(constraint: str, evidence: str) -> ConstraintCheck:
    return ConstraintCheck(breaches=[ConstraintBreach(constraint=constraint, evidence=evidence)])


# ══════════════════════════════════════════ 守卫 1：不能发明约束


def test_a_constraint_the_user_never_wrote_is_dropped() -> None:
    """**最重要的一条。** 否则模型可以自己编一条红线，再宣布它被踩了 ——
    而那条房源会因此根本不进评分。"""
    check = _check("near a cemetery", "heritage overlay HO214 applies to the facade")

    accepted, rejected = accepted_breaches(
        check, constraints=CONSTRAINTS, evidence_pool=report_text(_report())
    )

    assert accepted == []
    assert "not one of the stated constraints" in rejected[0][1]


def test_the_users_own_wording_wins_over_the_models_paraphrase() -> None:
    """模型复述成 "Fronts A Main Road" 也算命中，但存下来的是用户写的那一版 ——
    这条要进 `candidate_state.detail` 给人读，措辞该是他自己的。"""
    check = _check("Fronts A Main Road", "The property fronts Whitehorse Road, a six-lane arterial")

    accepted, _ = accepted_breaches(
        check, constraints=CONSTRAINTS, evidence_pool=report_text(_report())
    )

    assert [b.constraint for b in accepted] == ["fronts a main road"]


# ══════════════════════════════════════════ 守卫 2：引文必须在调研里


def test_evidence_quoted_from_the_research_is_accepted() -> None:
    check = _check("fronts a main road", "The property fronts Whitehorse Road, a six-lane arterial")

    accepted, rejected = accepted_breaches(
        check, constraints=CONSTRAINTS, evidence_pool=report_text(_report())
    )

    assert len(accepted) == 1
    assert rejected == []


def test_invented_evidence_takes_the_breach_down_with_it() -> None:
    """调研里没说的话 —— 哪怕它对这套房子完全可能为真。这条守卫分开的是
    「查出来的」与「推测的」，而两者的输出长得一模一样。"""
    check = _check("fronts a main road", "the street is busy during peak hour")

    accepted, rejected = accepted_breaches(
        check, constraints=CONSTRAINTS, evidence_pool=report_text(_report())
    )

    assert accepted == []
    assert "verbatim" in rejected[0][1]


def test_red_flags_are_quotable_too() -> None:
    """可引用范围包含 findings、red_flags、premium_attribution 与未决问题 ——
    `report_text` 的返回值就是那条边界的定义。"""
    check = _check("no off-street parking", "heritage overlay HO214 applies to the facade")

    accepted, _ = accepted_breaches(
        check, constraints=CONSTRAINTS, evidence_pool=report_text(_report())
    )

    assert len(accepted) == 1, "red_flags 里的句子也算调研说过的话"


def test_an_empty_evidence_string_is_rejected() -> None:
    accepted, rejected = accepted_breaches(
        _check("fronts a main road", "   "),
        constraints=CONSTRAINTS,
        evidence_pool=report_text(_report()),
    )
    assert accepted == []
    assert rejected


# ══════════════════════════════════════════ 正常路径就是空


def test_no_breaches_is_the_normal_outcome() -> None:
    accepted, rejected = accepted_breaches(
        ConstraintCheck(), constraints=CONSTRAINTS, evidence_pool=report_text(_report())
    )
    assert accepted == [] and rejected == []


def test_the_detail_line_names_the_constraint_and_quotes_the_proof() -> None:
    """这句话会进 `candidate_state.detail` —— 「为什么没给它评分」的答案，
    所以约束与证据都要在，只给其中一个都答不上。"""
    detail = breach_detail(
        [
            ConstraintBreach(
                constraint="fronts a main road",
                evidence="The property fronts Whitehorse Road, a six-lane arterial",
            )
        ]
    )

    assert "fronts a main road" in detail
    assert "Whitehorse Road" in detail
