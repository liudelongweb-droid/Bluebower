"""模型自由文本输出的合理性校验。design.md §3.4 / §4。

## 契约层此前防的全是结构

`Verdict.UNKNOWN` 让模型能说「这条判不了」，`FitScore.value=None` 让代码能说
「算不出分」，`CriterionProposal.rejection_reason` 让模型能说「这句我结构化不了」。
三处都很好，但它们共享同一个前提：**模型会诚实地使用这些出口**。

实测反例（27 Rob Roy Road）：`value_score=0.0`，`value_rationale="placeholder"`。
结构完全合法 —— 一个 `[0, 100]` 内的 float 加一个非空 str —— 于是它穿过
`StructuredOutputError`（那只管空输出与截断）、穿过 Pydantic 的类型校验、
落进数据库，还参与了看板排序。**「格式对、内容废」是此前没有任何一层在管的
失败模式**，而它的表现形式恰好是一个排在最前面的 0 分。

## 为什么是长度下限 + 占位词黑名单，而不是让模型自评

自评要再花一次调用，而且刚写出 "placeholder" 的那个模型没有理由能识别出
这是废话。这类退化输出的形态极其固定：空串、占位词、一两个词。确定性检查
抓得住且成本为零 —— 与 CLAUDE.md 的「Numeric work stays in code」同源。

## 极端分要求更长的理由

0 分和 100 分是这套 rubric 里最强的断言，也正是退化输出的落点（模型放弃时
`value_score` 塌到 0，而不是塌到 50）。所以它们的理由长度门槛更高：一个真的
判到 0 分的房源必然有具体的、说得出来的原因。

## 为什么校验器挂在 `ValuationJudgement` 而不是 `ValuationResult`

`ValuationJudgement` 是**模型刚吐出来**的那一层，在这里拦下才有得重试
（见 `InstrumentedAnthropic.parse` 的重试循环）。`ValuationResult` 会从数据库
读回来 —— 给它加校验会让已经落库的历史坏行在 API 上抛异常，把一个数据问题
变成一个可用性问题。同理，`CriterionAssessment` 不校验（代码也在构造它），
只校验纯模型输出的 `SemanticVerdict`。

## 语言

投诉文本**全部英文**：它们会被拼进重试请求发回给模型，按 CLAUDE.md 的规则
那是 prompt 文本。
"""

from __future__ import annotations

import re

MIN_RATIONALE_CHARS = 40
"""`fit_rationale` / `value_rationale` 的长度下限。

40 是按「最短的一句真话」定的：
"Asking is 12% under the suburb median with no red flags found." 是 61 字符，
而 "placeholder"（11）、"n/a"（3）、"Good value."（11）全在线下。
定得再高会开始误伤真实的简短判断。
"""

MIN_EVIDENCE_CHARS = 12
"""`SemanticVerdict.evidence` 的下限，比理由低得多。

`UNKNOWN` 的合法证据本来就短 —— "not mentioned"（13）是完全正确的回答。
这一档只拦 "yes" / "-" / "n/a" 这种字面上不含信息的。
"""

EXTREME_RATIONALE_CHARS = 80
"""极端 `value_score` 的理由长度下限。见模块 docstring。"""

EXTREME_MARGIN = 1.0
"""距 0 或 100 多近算「极端」。留 1 分余量而不是精确等于 —— 0.5 分与 0 分
在语义上没有区别，而模型偶尔会输出 0.0 之外的小数。"""

PLACEHOLDER_TEXTS: frozenset[str] = frozenset(
    {
        "placeholder",
        "placeholder text",
        "placeholder rationale",
        "rationale",
        "value rationale",
        "fit rationale",
        "n a",
        "na",
        "not applicable",
        "not available",
        "none",
        "no rationale",
        "no comment",
        "unknown",
        "tbd",
        "todo",
        "pending",
        "see above",
        "same as above",
        "as above",
        "string",
        "text",
        "example",
        "test",
        "xxx",
        "",
    }
)
"""**整段**归一化后与之逐字相等才算占位。

刻意不做前缀匹配：一条合法的理由完全可能以 "None of the comparable sales
support the asking price…" 开头，而 "none" 在这张表里。整段相等的判据不会
误伤它 —— 一句话不可能只有 "none" 三个字母还是真话。
"""

PLACEHOLDER_FRAGMENTS: tuple[str, ...] = (
    "lorem ipsum",
    "your rationale here",
    "insert rationale",
    "fill this in",
    "fill in later",
    "todo:",
    "<rationale",
)
"""这些片段出现在任何位置都算占位 —— 它们不可能是关于一套房子的真话。

与 `PLACEHOLDER_TEXTS` 分开是因为判据不同：这一组要抓的是「凑够了长度的
占位文本」，那正是长度下限漏掉的情况。
"""

_PUNCTUATION = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WHITESPACE = re.compile(r"\s+")


def _normalize(text: str) -> str:
    """小写、去标点、压空白。`"N/A."`、`"n/a"`、`"  N / A  "` 归一到 `"n a"`。"""
    return _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", text.lower())).strip()


def rationale_complaint(field: str, text: str, *, minimum: int = MIN_RATIONALE_CHARS) -> str | None:
    """检查一段模型写的说明文字。返回 `None` 表示通过，否则是给模型看的投诉。

    投诉文本要**说清哪里不对以及怎么改**，因为它会原样进重试请求 ——
    "invalid" 换不来一个更好的第二次尝试，"you wrote 11 characters, write the
    actual reason" 才行。
    """
    normalized = _normalize(text)
    if normalized in PLACEHOLDER_TEXTS:
        return (
            f"{field} was {text.strip()!r}, which is placeholder text, not a reason. "
            f"Write what you actually concluded and why."
        )
    for fragment in PLACEHOLDER_FRAGMENTS:
        if fragment in normalized or fragment in text.lower():
            return (
                f"{field} contains the placeholder {fragment!r}. "
                f"Write what you actually concluded and why."
            )
    stripped = text.strip()
    if len(stripped) < minimum:
        return (
            f"{field} was {len(stripped)} characters ({stripped!r}); at least {minimum} "
            f"are needed to state a reason rather than a verdict. Name the specific "
            f"evidence you used."
        )
    return None


def score_rationale_complaint(field: str, text: str, score: float) -> str | None:
    """带分数的说明文字：极端分要求更长的理由。见模块 docstring。

    普通分走 `MIN_RATIONALE_CHARS`，`score` 贴着 0 或 100 时走
    `EXTREME_RATIONALE_CHARS`。
    """
    extreme = score <= EXTREME_MARGIN or score >= 100.0 - EXTREME_MARGIN
    minimum = EXTREME_RATIONALE_CHARS if extreme else MIN_RATIONALE_CHARS
    complaint = rationale_complaint(field, text, minimum=minimum)
    if complaint is None or not extreme:
        return complaint
    return (
        f"{complaint} A score of {score:g} is the strongest claim this rubric allows, "
        f"so it needs the most specific justification, not the least."
    )
