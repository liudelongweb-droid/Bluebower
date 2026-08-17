"""消融实验的臂。design.md §7。

## 为什么它是一个契约而不是一个 CLI 参数

`eval.run --variant` 此前只把名字写进 `eval_run.variant` 一列 —— **不改变流水线行为**。
一个能接受 `--variant no_market_baseline` 却什么都不做的参数，会让消融表上出现
看起来完全像实验结果的数字：两行不同的臂名、两组几乎相同的指标，读的人会得出
「政府基线没什么用」这个结论，而实际上两次跑的是同一条流水线。

所以臂必须是**流水线读得到的配置**，且它落在契约层：worker 按它改行为，
`eval.run` 按它给指标打标签，两边读的是同一个定义。

## 三组对照（§7）

    no_market_baseline    有/无维州政府市场基线
    no_feedback_history   有/无检索式历史反馈上下文
    fixed_depth           Research 固定深度 vs 冲突驱动   ← 最能说明 agent 属性

⚠️ **`no_feedback_history` 现在会直接报错。** §5.6 的检索还没实现（`listing_embedding`
是 0 行），也就是说这一臂与 baseline **完全相同**。跑它会得到一对相同的数字并被
写进消融表 —— 那正是这个模块开头那段话要防的事。等检索落地再放开。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


class Variant(StrEnum):
    BASELINE = "baseline"
    """完整流水线。消融表里的对照组。"""
    NO_MARKET_BASELINE = "no_market_baseline"
    NO_FEEDBACK_HISTORY = "no_feedback_history"
    FIXED_DEPTH = "fixed_depth"


class VariantNotImplementedError(RuntimeError):
    """这一臂在当下与 baseline 无差别 —— 拒绝跑，而不是跑出一对假数字。"""


@dataclass(frozen=True, slots=True)
class Ablation:
    """一次运行的行为开关。默认值就是完整流水线。"""

    variant: Variant = Variant.BASELINE

    market_baseline: bool = True
    """False ⇒ 不查 `market_baseline`，divergence 退化成只看挂牌时长。

    这一臂测的是「政府数据到底贡献了多少」：关掉它之后，要价 vs 中位价、
    四季度趋势、以及 Valuation prompt 里那段市场基线全部消失。
    """

    research_depth: Literal["conflict_driven", "fixed"] = "conflict_driven"
    """`fixed` ⇒ 每个候选都调研（不由 Triage 决定），且用固定清单式 prompt。

    对照的是**触发与深度都归模型**（冲突驱动）与**两者都写死**（固定深度）。
    这一臂的成本会明显更高 —— 那恰恰是要测的量之一。
    """

    @property
    def fixed_depth(self) -> bool:
        return self.research_depth == "fixed"

    @classmethod
    def from_variant(cls, name: str | None) -> Ablation:
        """臂名 → 行为。`None` 与 `"baseline"` 都给完整流水线。

        未知名字**报错而不是回落到 baseline**：拼错一个臂名却拿到 baseline 的行为，
        意味着消融表里那一行的标签与它实际跑的东西不一致 —— 而这是这张表唯一
        不能出错的地方。
        """
        if name is None or name == Variant.BASELINE:
            return cls()

        try:
            variant = Variant(name)
        except ValueError:
            known = ", ".join(v.value for v in Variant)
            raise ValueError(f"unknown ablation variant {name!r}; known: {known}") from None

        if variant is Variant.NO_FEEDBACK_HISTORY:
            raise VariantNotImplementedError(
                "no_feedback_history 与 baseline 目前完全相同 —— §5.6 的历史反馈检索"
                "还没实现（listing_embedding 是 0 行）。跑它只会在消融表里留下一对"
                "看起来像实验结果的相同数字。"
            )
        if variant is Variant.NO_MARKET_BASELINE:
            return cls(variant=variant, market_baseline=False)
        return cls(variant=variant, research_depth="fixed")
