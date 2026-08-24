"""准则重排的**回测** —— 换一个优先级顺序，指标会怎么动。design.md §5.1.1 / §7。

## 这一整个模块不花钱

权重来自顺序（Rank-Order Centroid），而顺序变了并不改变任何一条**判定**：
「土地 620 平」是不是满足 `land ≥ 500` 与土地排第几名毫无关系。变的只有
`aggregate_fit` 里那组权重。

于是「把土地和通勤对调会更贴合我的标注吗」这个问题，可以拿库里已有的
`criterion_assessment` 直接算出来 —— 不重跑流水线、不调模型、不产生一分钱。
这是整个反馈回路里唯一一处**可以先看结果再决定要不要改**的地方，所以提案卡上
写的是两个真实的数字，而不是一句「这样可能更好」。

## 为什么只试相邻交换

n 条准则的全排列是 n!，六条就是 720 种 —— 而且那 720 个「最优」里，绝大多数只是
在十来条标注上过拟合出来的噪音。相邻交换只有 n−1 种（O(n)），且每一种都能用一句
人话说清楚：「把通勤排到土地前面」。一次只动一步，用户看得懂，也回得去。

## 排序质量由谁裁定：Spearman，不是 precision@10

`precision@k` 在 `n <= k` 时**完全不看排序**（见 `metrics` 的模块 docstring）：
标注只有十来条而 k=10 时，系统 top-10 就是全部候选，怎么排都是同一个数。而这正是
这个功能刚上线时的状态 —— 拿它当裁判，第一批提案会全部建立在一个与排序无关的
数字上。

所以门槛挂在 `spearman_fit` 上（它逐条比较秩，没有 k 这个截断），precision@k
一起报出来但**退化时不参与判断**，且卡片上要如实标出它退化了。

## 三道拒绝

    标注 < MIN_LABELS        样本太少，秩相关本身就在乱跳（与 MIN_SAMPLE 同一个数）
    基线 Spearman 算不出来   标注全同分或不足三条 —— 没有可比的基准
    增益 <= MIN_GAIN         在噪音带里，换个顺序等于什么都没做

任何一条命中都返回 `None`：**没有提案是一等公民的结果**，不是错误。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .criteria import Criterion, CriterionAssessment, aggregate_fit
from .evaluation import FIT_RELEVANT
from .metrics import PrecisionAtK, precision_at_k, spearman
from .weights import weights_from_ranking

MIN_LABELS = 10
"""少于这么多条已标注房源就不提案。

**与 `bluebower_curator.quality.MIN_SAMPLE` 是同一个数字、同一个理由**：n=4 时
挪动一条房源的位置能把 Spearman 从 −0.95 翻到 +0.4，那种「改进」解释不了任何事。
两处刻意各自写死而不共享常量 —— 契约层不该 import curator，而把它提到契约层又会
让「quality agent 的样本门槛」这件事出现在一个与它无关的模块里。
"""

MIN_GAIN = 0.05
"""Spearman 至少要涨这么多才值得提。

与 `quality.NOISE_BAND` 同值同因：指标本身在抖，把每一次 0.01 都做成一张提案卡，
等于教人把这个功能整块忽略掉。
"""

PRECISION_K = 10
"""与 `eval.harness.PRECISION_K` 一致 —— 提案卡上的数字要能和评估曲线对得上。"""


@dataclass(frozen=True, slots=True)
class LabelledListing:
    """一套**既有准则判定、又有人工 fit 标注**的房源 —— 回测的输入单元。

    两者缺一不可：没有判定就没法按新权重重算分数，没有标注就没有可比对的真相。
    库里两者的交集通常远小于任何一边。
    """

    listing_id: str
    assessments: list[CriterionAssessment]
    labelled_fit: int
    """1–10，人给的。`FIT_RELEVANT` 及以上算「相关」，precision@k 的分子数它。"""


@dataclass(frozen=True, slots=True)
class RankingMeasurement:
    """一个顺序在这批标注上的表现。"""

    spearman_fit: float | None
    """系统分数与人工 fit 的秩相关。`None` = 算不出来（方差为零或不足三条）。"""
    precision: PrecisionAtK
    """一起报出来，但 `degenerate` 为真时不参与判断。"""
    scored: int
    """真算出分数的房源数 —— 一条准则都判不出来的房源不进排名（`FitScore.value`
    为 `None`），它们既不该算 0 分，也不该被悄悄当作不存在。"""


@dataclass(frozen=True, slots=True)
class RankingProposal:
    """一条「把 A 排到 B 前面」的提案，连同它的前后对比。

    **产物到此为止。** 它不写库、不改准则集 —— 用户接受之后，前端把新顺序放进
    编辑器成为未保存的草稿，随整集 `PUT /criteria` 保存，与其它提案走同一条路。
    """

    moved_key: str
    """被上移的那条准则。"""
    moved_label: str
    over_key: str
    """被它越过的那条。"""
    over_label: str
    order: list[str]
    """新的完整顺序（准则 key，含否决项，位置不变）。前端照它重排草稿。"""

    before: RankingMeasurement
    after: RankingMeasurement

    @property
    def gain(self) -> float:
        """Spearman 的增益。两侧都非 None 时才构造得出提案，所以这里不会是 None。"""
        assert self.before.spearman_fit is not None and self.after.spearman_fit is not None
        return self.after.spearman_fit - self.before.spearman_fit


def measure(
    criteria: Sequence[Criterion],
    listings: Sequence[LabelledListing],
    *,
    k: int = PRECISION_K,
) -> RankingMeasurement:
    """按**给定顺序**推导权重、重算每套房的 fit、与人工标注比。

    权重走 `weights_from_ranking` 而不是读 `criterion.weight` —— 那个字段是上一次
    保存时算好的，与传进来的这个顺序无关。用它等于回测了一个假的顺序。
    """
    weights = {c.key: c.weight for c in weights_from_ranking(criteria) if not c.veto}

    scored: list[tuple[str, float, int]] = []
    for item in listings:
        fit = aggregate_fit(item.assessments, weights)
        if fit.value is None:
            # 一条准则都判不出来。给 0 分会让它在排名末尾，而那是编造出来的
            # 位置 —— 它应当退出这次比较，与 `aggregate_fit` 把 UNKNOWN 踢出
            # 分母是同一条线。
            continue
        scored.append((item.listing_id, fit.value, item.labelled_fit))

    scored.sort(key=lambda row: row[1], reverse=True)
    relevant = {row[0] for row in scored if row[2] >= FIT_RELEVANT}

    return RankingMeasurement(
        spearman_fit=spearman([row[1] for row in scored], [float(row[2]) for row in scored]),
        precision=precision_at_k([row[0] for row in scored], relevant, k),
        scored=len(scored),
    )


def propose_reordering(
    criteria: Sequence[Criterion],
    listings: Sequence[LabelledListing],
    *,
    k: int = PRECISION_K,
) -> RankingProposal | None:
    """当前顺序 vs 所有相邻交换，最好的那个 —— 或者 `None`。

    `None` 的三种来路见模块 docstring。它们都不是错误：**大多数时候正确答案就是
    「你的顺序没问题」**，而一个总能挤出一条建议的功能会很快被学会忽略。
    """
    if len(listings) < MIN_LABELS:
        return None

    order = list(criteria)
    baseline = measure(order, listings, k=k)
    if baseline.spearman_fit is None:
        return None

    # 否决项不占 ROC 的排位，交换它们改变不了任何权重 —— 会算出一模一样的
    # 指标，然后作为一条「改进 0.000」的候选混进来。
    swappable = [i for i, c in enumerate(order) if not c.veto]

    best: RankingProposal | None = None
    for position, index in enumerate(swappable[1:], start=1):
        above = swappable[position - 1]
        candidate = list(order)
        candidate[above], candidate[index] = candidate[index], candidate[above]

        result = measure(candidate, listings, k=k)
        if result.spearman_fit is None:
            continue
        gain = result.spearman_fit - baseline.spearman_fit
        if gain <= MIN_GAIN or (best is not None and gain <= best.gain):
            continue

        best = RankingProposal(
            moved_key=order[index].key,
            moved_label=order[index].label,
            over_key=order[above].key,
            over_label=order[above].label,
            order=[c.key for c in candidate],
            before=baseline,
            after=result,
        )
    return best
