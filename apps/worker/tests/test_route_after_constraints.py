"""router E —— 业务级重路由：查出的事实能改变路径，不只是改变分数。

在这条边之前，一套被证实「临主干道」（而用户明写着不要）的房源仍会走完
Valuation（Opus，$0.078），带着略低的分数出现在看板上。红旗只是 prompt 里的一段
文本，不是一个决策。

这个文件锁的就是「它现在是一个决策」。
"""

from __future__ import annotations

from typing import Any

from bluebower_contracts import ConstraintBreach
from bluebower_worker.graph import route_after_constraints

BREACH = ConstraintBreach(
    constraint="fronts a main road",
    evidence="The property fronts Whitehorse Road, a six-lane arterial",
)


def test_a_breach_skips_valuation() -> None:
    """**本文件最重要的一条。** 省下的正是这条流水线上最贵的一次调用。"""
    state: Any = {"breaches": [BREACH]}
    assert route_after_constraints(state) == "persist"


def test_no_breach_goes_on_to_valuation() -> None:
    for state in ({"breaches": []}, {}):
        assert route_after_constraints(state) == "valuation"  # type: ignore[arg-type]


def test_the_absent_key_behaves_like_no_breach() -> None:
    """`breaches` 是 `total=False` 的键 —— 复用 research 的那条路径上它压根不会被写。
    缺键必须等价于「没有违反」，否则跳过调研的候选会被误判成不合格。"""
    state: Any = {"research_rounds": 1}
    assert route_after_constraints(state) == "valuation"
