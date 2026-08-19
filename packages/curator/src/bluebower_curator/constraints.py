"""调研之后的硬约束复核 —— 让「查出来不合格」有一条出路。design.md §3.1.2 / §5.1.2。

## 这一步存在之前发生的事

Research 查出 `red_flags: ["fronts a main road"]`，而用户的偏好里**明写着**
`negative_constraints: ["fronts a main road"]`。此前这串文本只被拼进 Valuation 的
prompt，于是：Opus 花 $0.078 给这套房子打一个略低的分，它照常出现在看板上。

**发现问题只能改变分数，不能改变路径。** 这个模块补的就是那条路径。

## 与 A 阶段硬过滤的区别

    passes_hard_filter        一开始就知道不合格 —— 预算、房数、面积，库里有的字段
    这里                      查了才知道 —— 临主干道、遗产叠加层、洪水区

两者的终态刻意分开（`SKIPPED_HARD_FILTER` / `DISQUALIFIED_BY_RESEARCH`）：合并之后
「调研到底带来了什么」就无法回答，而那正是这套系统里最贵的一步要证明的东西。

## 为什么是模型判断，而不是字符串匹配

两边都是自由文本：红旗是 "the property fronts Whitehorse Road, a six-lane arterial"，
约束是 "fronts a main road"。这是**判断**，不是算术 —— 关键词匹配会同时漏掉
"backs onto the freeway" 和误伤 "a short walk to the main road shops"。

用 Haiku、极小 max_tokens，且它挡在 Opus 前面：一次拦截省下的钱是这次调用的一百倍。

## 两条守卫都在代码里

模型只能**指认**，不能**发明**：

1. `constraint` 必须逐字是用户写下的某一条 —— 否则模型可以自己编一条红线再宣布它被踩了
2. `evidence` 必须逐字出现在调研报告里 —— 这是「查出来的」与「推测的」之间唯一的区别

与 `collector.normalize` 的引文守卫是同一条原则，理由也相同：两种输出长得一模一样。
"""

from __future__ import annotations

import logging
import re

from bluebower_contracts import (
    ConstraintBreach,
    ConstraintCheck,
    ResearchReport,
    UserPreference,
)
from bluebower_telemetry import ROUTES, InstrumentedAnthropic

log = logging.getLogger(__name__)


def report_text(report: ResearchReport) -> str:
    """模型能引用的全部文本。**引文守卫是对着它做的**，所以这个函数就是
    「可以被引用的范围」的定义 —— 与 normalize 的 `source_text_of` 同一个角色。"""
    parts = [f.claim for f in report.findings]
    parts += report.red_flags
    parts += report.premium_attribution
    parts += report.unresolved_questions
    return "\n".join(p for p in parts if p)


def _norm(text: str) -> str:
    """比对用的归一化：折叠空白、统一大小写。**不做更多** —— 去标点会让
    「几乎对得上」也算通过，而守卫的全部意义就在于不允许几乎。"""
    return re.sub(r"\s+", " ", text).strip().lower()


def accepted_breaches(
    check: ConstraintCheck,
    *,
    constraints: list[str],
    evidence_pool: str,
) -> tuple[list[ConstraintBreach], list[tuple[ConstraintBreach, str]]]:
    """过掉模型编的部分，返回 (采纳, 被拒 + 原因)。**纯函数。**

    这一层的价值全在这里：一条「查出来违反了」与一条「猜它可能违反」在输出上
    完全一样，都能过 schema，落库之后再也分不出来。所以两条守卫是与的关系，
    不是投票。
    """
    accepted: list[ConstraintBreach] = []
    rejected: list[tuple[ConstraintBreach, str]] = []
    known = {_norm(c): c for c in constraints}
    haystack = _norm(evidence_pool)

    for breach in check.breaches:
        canonical = known.get(_norm(breach.constraint))
        if canonical is None:
            # 守卫 1：模型不能发明一条约束再宣布它被踩了
            rejected.append((breach, f"{breach.constraint!r} is not one of the stated constraints"))
            continue
        if not breach.evidence.strip() or _norm(breach.evidence) not in haystack:
            # 守卫 2：引文不在调研报告里 ⇒ 这不是查出来的，是推测的
            rejected.append((breach, "evidence does not appear verbatim in the research report"))
            continue
        # 用用户原样的写法覆盖模型的复述 —— 这条要进 candidate_state.detail 给人读
        accepted.append(breach.model_copy(update={"constraint": canonical}))

    return accepted, rejected


_SYSTEM = """You check whether facts uncovered by a property investigation violate the
buyer's stated dealbreakers.

You are not judging whether the property is good. You are answering one question per
dealbreaker: **does the research show this is true of this property?**

## Rules

- Report a breach only when the research **states** it. Not when it hints at it, and
  not when it is merely plausible for a property of this type or location.
- Copy the dealbreaker **verbatim** from the list you are given. A breach naming a
  constraint that is not on that list is discarded.
- Copy the sentence fragment that proves it **verbatim** from the research. A breach
  whose evidence cannot be found in the research is discarded — so paraphrasing loses
  you the breach.
- Returning an empty list is the normal outcome and costs you nothing. A wrong breach
  stops the property from being scored at all, which is far more expensive than a
  missed one: the next round re-checks it, and the buyer still sees the red flags on
  the card either way.
"""


def _user_prompt(report: ResearchReport, constraints: list[str]) -> str:
    listed = "\n".join(f"- {c}" for c in constraints)
    return f"""## The buyer's stated dealbreakers
{listed}

## What the investigation found (this is the only text you may quote)
{report_text(report)}
"""


async def check_constraints(
    report: ResearchReport,
    preference: UserPreference,
    *,
    client: InstrumentedAnthropic,
) -> ConstraintCheck:
    """复核一次。**没有约束、或调研什么都没查到时不调模型。**"""
    constraints = list(preference.negative_constraints)
    pool = report_text(report)
    if not constraints or not pool.strip():
        return ConstraintCheck()

    check = await client.parse(
        route=ROUTES["constraint_check"],
        output_format=ConstraintCheck,
        system=_SYSTEM,
        messages=[{"role": "user", "content": _user_prompt(report, constraints)}],
        span_name="llm.constraint_check",
    )
    accepted, rejected = accepted_breaches(check, constraints=constraints, evidence_pool=pool)
    for breach, why in rejected:
        log.warning("constraint check: dropped %r — %s", breach.constraint, why)
    return check.model_copy(update={"breaches": accepted})


def breach_detail(breaches: list[ConstraintBreach]) -> str:
    """写进 `candidate_state.detail` 的那句话 —— 「为什么没给它评分」的答案。"""
    return "; ".join(f"{b.constraint} ({b.evidence[:80]})" for b in breaches)
