"""消融臂真的改变行为。design.md §7。

**这个文件存在的理由是一句已经写在 `eval/run.py` 里的警告**：一个能接受
`--variant no_market_baseline` 却什么都不做的参数，会让消融表上出现看起来完全
像实验结果的数字 —— 两行不同的臂名、两组几乎相同的指标，而两次跑的是同一条
流水线。那张表是简历上最有价值的数字，也是唯一一处「假数据看起来最像真数据」的地方。

所以这里断言的不是「开关能设」，而是**开关设了之后有东西不一样**：
路由改了、prompt 换了、市场基线真的没进 prompt。
"""

from __future__ import annotations

import pytest
from bluebower_contracts import (
    Ablation,
    DivergenceSignal,
    TrendDirection,
    TriageDecision,
    Variant,
    VariantNotImplementedError,
)
from bluebower_curator.research import (
    _SYSTEM,  # pyright: ignore[reportPrivateUsage]
    _SYSTEM_FIXED_DEPTH,  # pyright: ignore[reportPrivateUsage]
)
from bluebower_worker.graph import route_after_triage

# ══════════════════════════════════════════ 臂名 → 行为


def test_baseline_is_the_full_pipeline() -> None:
    for name in (None, "baseline"):
        ablation = Ablation.from_variant(name)
        assert ablation.market_baseline
        assert not ablation.fixed_depth


def test_no_market_baseline_turns_the_baseline_off_and_nothing_else() -> None:
    ablation = Ablation.from_variant("no_market_baseline")
    assert not ablation.market_baseline
    assert not ablation.fixed_depth, "一次只动一个变量 —— 否则测出来的差异归因不了"


def test_fixed_depth_changes_research_and_nothing_else() -> None:
    ablation = Ablation.from_variant("fixed_depth")
    assert ablation.fixed_depth
    assert ablation.market_baseline


def test_no_feedback_history_changes_retrieval_and_nothing_else() -> None:
    """这一臂此前**拒绝运行** —— 那时 §5.6 的检索还没实现，两臂完全相同，跑它只会
    在消融表里留下一行假的对照。

    现在 baseline 真的会检索历史反馈（`history.py` 的全文检索基线），于是它可以跑了。
    这条测试守的是「放开」这个动作本身：`feedback_history` 必须真的被关掉，
    而其余开关一个都不能动 —— 否则测出来的差异归因不了。
    """
    ablation = Ablation.from_variant(Variant.NO_FEEDBACK_HISTORY)
    assert not ablation.feedback_history
    assert ablation.market_baseline
    assert not ablation.fixed_depth


def test_the_escape_hatch_for_an_unimplemented_arm_is_still_there() -> None:
    """`VariantNotImplementedError` 现在没有触发点了，但它必须留着。

    下一个只写了名字、还没改流水线行为的臂（§5.6 的 embedding 版就是下一个）
    要用它 —— 而没有它的话，那个臂的默认行为会是「静默地跑成 baseline」，
    这正是整个模块开头那段话要防的事。
    """
    assert issubclass(VariantNotImplementedError, RuntimeError)


def test_a_misspelled_arm_is_an_error_not_a_silent_baseline() -> None:
    """拼错臂名却拿到 baseline 的行为，意味着表里那一行的标签与它实际跑的东西
    不一致 —— 而这是这张表唯一不能出错的地方。"""
    with pytest.raises(ValueError, match="unknown ablation variant"):
        Ablation.from_variant("no_market_baselines")


# ══════════════════════════════════════════ 路由真的变了


def _state(needs_research: bool) -> dict[str, object]:
    return {
        "triage": TriageDecision(needs_research=needs_research, reason="test"),
        "divergence": DivergenceSignal(
            asking_vs_median_pct=None,
            asking_vs_avm_pct=None,
            trend_direction=TrendDirection.FLAT,
            days_on_market_vs_median=1.0,
            divergence_score=0.0,
        ),
    }


def test_conflict_driven_lets_triage_decide() -> None:
    assert route_after_triage(_state(True)) == "research"  # type: ignore[arg-type]
    assert route_after_triage(_state(False)) == "valuation"  # type: ignore[arg-type]


def test_fixed_depth_researches_even_when_triage_says_no() -> None:
    """这一臂对照的是「触发与深度都归模型」与「两者都写死」，所以绕过 Triage
    是这条对照的定义本身。"""
    ablation = Ablation.from_variant("fixed_depth")

    assert route_after_triage(_state(False), ablation=ablation) == "research"  # type: ignore[arg-type]


def test_omitting_the_ablation_keeps_production_behaviour() -> None:
    """默认参数必须让主流水线一个字节都不变 —— 消融是实验，不是新默认。"""
    assert route_after_triage(_state(False), ablation=None) == "valuation"  # type: ignore[arg-type]
    assert route_after_triage(_state(False), ablation=Ablation()) == "valuation"  # type: ignore[arg-type]


# ══════════════════════════════════════════ prompt 真的换了


def test_the_fixed_depth_prompt_prescribes_the_depth() -> None:
    assert "Do not stop early" in _SYSTEM_FIXED_DEPTH
    assert "get_school_zones" in _SYSTEM_FIXED_DEPTH


def test_the_default_prompt_still_leaves_termination_to_the_model() -> None:
    """冲突驱动那一臂的**卖点**就是终止条件归模型（§3.3）。这条测试守着它 ——
    固定深度的 prompt 写完之后，最容易的错是顺手把两份 prompt 统一掉。"""
    assert "When to stop" in _SYSTEM
    assert "Do not stop early" not in _SYSTEM


def test_both_prompts_keep_the_same_output_requirements() -> None:
    """两份 prompt 只该差在终止条件上。措辞差异会混进实验结果里，
    而那不是要测的变量。"""
    for shared in ("must carry a source", "premium_attribution", "red_flags", "confidence"):
        assert shared in _SYSTEM
        assert shared in _SYSTEM_FIXED_DEPTH
