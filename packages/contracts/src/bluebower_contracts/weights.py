"""从优先级排序推导权重 —— Rank-Order Centroid。design.md §5 / `WeightSource`。

## 为什么是排序，不是滑杆

滑杆要求用户回答「土地值 0.30 还是 0.28」，而那个问题他答不上来 —— 也没人答得上来。
决策分析里反复验证过的一件事：**人对顺序的判断远比对数值的判断稳定**。同一个人
两周后重排一次顺序基本一致，重填一次数字则不然。

ROC 把这个稳定的输入变成数字：给定一个排序，与它相容的权重向量构成一个凸多胞形
（`w₁ ≥ w₂ ≥ … ≥ wₙ ≥ 0`，`Σw = 1`），ROC 取的是这个多胞形的**形心** ——
在「只知道顺序」这个信息量下，它是唯一没有额外假设的那个点。

    w_i = (1/n) · Σ(j=i..n) 1/j

    n=1  [1.0]
    n=2  [0.75, 0.25]
    n=3  [0.6111, 0.2778, 0.1111]
    n=6  [0.4083, 0.2417, 0.1583, 0.1028, 0.0611, 0.0278]

⚠️ **头部很陡。** 六条准则时第一名拿 0.41、最后一名 0.028 —— 这不是 bug，是
「只告诉我顺序」这个前提的必然结果。用户若觉得第二名不该只有第一名的六成，
他表达的其实是一个比排序更强的信息（比值），那要走 `WeightSource.PAIRWISE`。

## 加一条准则，其余每一条的权重都会变

这是 ROC 的定义决定的，不是副作用：权重来自「在 n 条里排第几」，n 变了，每个
位置的形心就都变了。准则的增删因此**必然**触发全量重评 —— 与改一条准则的参数
同一套语义（`CriterionSet` 是版本化的，`eval_run.rubric_version` 据此归因）。

反过来说，不做这一步的话，增删功能就把这套设计架空了：加一条准则后其余各条的
相对权重全变了，而用户只能拿滑杆手动去调平。

## 否决项不参与排序

`veto` 走硬过滤，权重恒为 0（`CriterionSet` 的 validator 强制这一点）。把它们
放进排序会挤占位置、稀释其余准则 —— 一条「必须在学区内」既然已经能直接淘汰
房源，就不该再在加权和里占 0.24。

## 语言

`weight_rationale` **英文** —— 它会展示在 UI 上（CLAUDE.md 语言规则）。
"""

from __future__ import annotations

from collections.abc import Sequence

from .criteria import Criterion, WeightSource

WEIGHT_PRECISION = 4
"""权重保留几位小数。

⚠️ 舍入后 `Σw` 可能是 0.9999 而不是 1 —— **这没有关系**：`aggregate_fit` 本来
就用实际权重和做分母（判不了的准则还要从分母里剔除，那时它更不可能是 1）。
为了凑整去改最后一项反而会让「排第 n 名的权重」不再等于公式给的值。
"""


def rank_order_centroid(n: int) -> list[float]:
    """n 个位次的 ROC 权重，从第一名到第 n 名。

    `n <= 0` 返回空表 —— 一条非否决准则都没有是真实状态（全是否决项，或者
    准则集还空着），不是错误。
    """
    if n <= 0:
        return []
    tail = 0.0
    weights: list[float] = []
    # 从最后一名往前累加 Σ(j=i..n) 1/j —— 正着算是 O(n²)，倒着算是 O(n)，
    # 而且倒着加的是从小到大的项，浮点误差更小。
    for j in range(n, 0, -1):
        tail += 1.0 / j
        weights.append(round(tail / n, WEIGHT_PRECISION))
    weights.reverse()
    return weights


def rank_rationale(rank: int, total: int) -> str:
    """`weight_rationale` 的文本。**英文**，会展示在 UI 上。

    要说清两件事：这个数是从哪个位次来的，以及它会随准则总数变化 ——
    后者是用户下次加一条准则后看到所有权重都变了时唯一的解释。
    """
    return (
        f"Ranked {rank} of {total} by priority; Rank-Order Centroid weight for that "
        f"position. Adding or removing a criterion changes every weight."
    )


def weights_from_ranking(criteria: Sequence[Criterion]) -> list[Criterion]:
    """按**列表顺序**当作优先级排序，返回带 ROC 权重的副本。

    列表顺序即排序 —— 不引入单独的 `rank` 字段。理由是单一事实来源：
    有了 `rank` 字段就有了「列表顺序与 rank 不一致」这种状态，而它无解且
    一定会出现（前端按一个排、后端按另一个存）。

    否决项**留在返回的列表里、留在原位**，只是权重固定为 0 且不占排位。
    从列表里剔掉它们会让调用方以为准则被删了。

    幂等：对已经推导过的准则再跑一次得到同样的结果。
    """
    ranked = [c for c in criteria if not c.veto]
    weights = rank_order_centroid(len(ranked))
    by_key = {c.key: (i + 1, weights[i]) for i, c in enumerate(ranked)}

    out: list[Criterion] = []
    for criterion in criteria:
        if criterion.veto:
            # veto 带权重会被 CriterionSet 的 validator 拒掉。传进来的若非 0
            # 就在这里归零 —— 那是调用方的错，但拒掉整集只会把一个可自愈的
            # 状态变成一次保存失败。
            out.append(
                criterion.model_copy(
                    update={
                        "weight": 0.0,
                        "weight_source": WeightSource.USER_RANKING,
                        "weight_rationale": "Veto criterion — excluded from the weighting "
                        "and applied by the hard filter instead.",
                    }
                )
            )
            continue
        rank, weight = by_key[criterion.key]
        out.append(
            criterion.model_copy(
                update={
                    "weight": weight,
                    "weight_source": WeightSource.USER_RANKING,
                    "weight_rationale": rank_rationale(rank, len(ranked)),
                }
            )
        )
    return out
