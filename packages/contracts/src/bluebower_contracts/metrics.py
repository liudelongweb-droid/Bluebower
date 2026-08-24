"""排序指标 —— **纯算术，不碰数据库、不碰模型**。design.md §7。

## 为什么它在契约层而不在 `eval/`

它原本住在 `eval/metrics.py`，那时唯一的消费方是评估流水线。现在有第二个：
准则重排的**回测**（`reweight.py`）要在 API 进程里当场算出「按新顺序排，
precision@10 从 0.62 变成 0.71」，而 `eval/` 不是 workspace 包 —— API 的镜像里
根本没有它。

抄一份过来是不行的：两份 Spearman 迟早会在并列秩的处理上分家，而那种分家不会
报错，只会让提案卡上的数字和评估曲线上的数字对不上，且没人知道该信哪个。所以
定义搬到这里，`eval.metrics` 从这里 import 并原样再导出 —— 它仍然是评估那一侧
的入口，只是不再拥有这些函数。

契约层收留它们并不勉强：`aggregate_fit` 与 `weights_from_ranking` 早就在这里，
它们同属一类东西 —— 关于分数的纯函数，没有依赖，可以单独测。

## 两个「看起来正常」的退化

**precision@k 在 `n <= k` 时完全不看排序。** 候选只有 6 套而 k=10，系统返回的
top-10 就是全部 6 套 —— 于是 `precision@10 = 相关数 / 6`，把排序打乱也是同一个
数。它不会报错，不会是 0 或 1 这种可疑值，它就是一个「看起来合理」的 0.67。
`PrecisionAtK.degenerate` 是这件事唯一的出口，`gate.py` 拒绝对它设门禁，
而 `reweight.py` 拒绝拿它做提案。

**Spearman 在方差为零时是 0/0。** 所有房源标同一个分（标注者偷懒或候选确实
高度同质）会让分母为零。返回 `None` 而不是 0.0 —— 0.0 是「毫无相关性」这句
断言，而实际情况是「这个数算不出来」。这与 `Verdict.UNKNOWN` 是同一条线。

## 为什么不用 scipy

`spearmanr` 会顺带给出 p 值，但为此引入 scipy（连同 BLAS）不值得 —— Spearman
就是秩上的 Pearson，含并列的平均秩处理不到二十行。p 值在 n=6 时本来也没有
解释力，与其给一个假精确的数字，不如把 `n` 一起记进 `detail` 让读的人自己判断。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


def average_ranks(values: Sequence[float]) -> list[float]:
    """升序平均秩。**并列必须取平均秩，不能按出现顺序编号。**

    按顺序编号会凭空造出一个排序：三个都标 4 分的房源被排成 1/2/3 名，
    Spearman 于是把标注者根本没表达的偏好当成了信号。
    """
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        shared = (i + j) / 2 + 1  # 秩从 1 开始
        for k in range(i, j + 1):
            ranks[order[k]] = shared
        i = j + 1
    return ranks


MIN_SPEARMAN_N = 3
"""少于三个点算不出有意义的秩相关 —— 两个点的 ρ 恒为 ±1。"""


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """秩相关系数。**算不出来时返回 `None`，不返回 0。**

    算不出来有两种：样本太少，或某一侧全部相同（方差为零，分母是 0）。
    两种都不是「不相关」，而是「这个问题问不了」。
    """
    if len(xs) != len(ys):
        raise ValueError(f"spearman needs equal-length inputs, got {len(xs)} and {len(ys)}")
    n = len(xs)
    if n < MIN_SPEARMAN_N:
        return None

    rx, ry = average_ranks(xs), average_ranks(ys)
    mean_x, mean_y = sum(rx) / n, sum(ry) / n
    dx = [r - mean_x for r in rx]
    dy = [r - mean_y for r in ry]

    var_x = sum(d * d for d in dx)
    var_y = sum(d * d for d in dy)
    if var_x == 0 or var_y == 0:
        return None
    return sum(a * b for a, b in zip(dx, dy, strict=True)) / (var_x * var_y) ** 0.5


@dataclass(frozen=True, slots=True)
class PrecisionAtK:
    """precision@k 连同**判断它可不可信所需的全部上下文**。

    只返回一个 float 是这个指标最常见的用法，也是它最容易骗人的用法。
    这里把分母、样本量、相关数一起带出来 —— 它们会原样进 `eval_metric.detail`，
    于是看板上的每个 0.67 都能被追问「几个里的几个」。
    """

    value: float
    k: int
    """实际使用的 k = min(要求的 k, n)。"""
    n: int
    """参与排名的房源数（既有系统分数、又有人工标注的那些）。"""
    relevant: int
    """人工标注判为相关的总数。"""
    hits: int
    """系统 top-k 里命中相关的个数。"""
    degenerate: bool
    """这个数字不反映排序质量。见模块 docstring。"""
    reason: str = ""
    """`degenerate` 为真时说明是哪一种退化。**英文** —— 它会进 detail 并展示。"""

    def as_detail(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "n": self.n,
            "relevant": self.relevant,
            "hits": self.hits,
            "degenerate": self.degenerate,
            "reason": self.reason,
        }


def precision_at_k(ranked_ids: Sequence[str], relevant_ids: set[str], k: int = 10) -> PrecisionAtK:
    """系统排前 k 名的里面，有多少是标注者认为值得看的。

    `ranked_ids` 必须**已按系统分数降序**排好。相关性来自人工标注
    （见 `labels.relevant_ids`），不是来自分数本身 —— 拿分数定义相关再用分数
    去检验，测的只是排序函数与自己一致。
    """
    n = len(ranked_ids)
    effective_k = min(k, n)
    if effective_k == 0:
        return PrecisionAtK(0.0, 0, 0, 0, 0, True, "no listing had both a score and a label")

    top = ranked_ids[:effective_k]
    hits = sum(1 for listing_id in top if listing_id in relevant_ids)
    relevant = len(relevant_ids)

    reason = ""
    if n <= k:
        reason = (
            f"only {n} listings scored against k={k} — every listing is inside the "
            f"top-k, so this number does not depend on the ranking at all"
        )
    elif relevant == 0:
        reason = "no listing was labelled relevant — precision is 0 by construction"
    elif relevant >= n:
        reason = "every listing was labelled relevant — precision is 1 by construction"

    return PrecisionAtK(
        value=hits / effective_k,
        k=effective_k,
        n=n,
        relevant=relevant,
        hits=hits,
        degenerate=bool(reason),
        reason=reason,
    )
