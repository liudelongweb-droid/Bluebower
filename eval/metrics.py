"""评估指标 —— 这一层现在只剩 `Metric`，算术在契约层。design.md §7。

## 函数搬走了，入口没有

`average_ranks` / `spearman` / `precision_at_k` / `PrecisionAtK` 现在定义在
`bluebower_contracts.metrics`，本模块原样再导出它们 —— `from eval.metrics import
spearman` 仍然成立，评估这一侧不需要知道它们搬了家。

**搬家的理由是第二个消费方**：准则重排的回测（`bluebower_contracts.reweight`）
要在 API 进程里算 precision@10 与 Spearman，而 `eval/` 不是 workspace 包，API 的
镜像里没有它。抄一份过去的话，两份 Spearman 会在并列秩的处理上悄悄分家，而症状是
提案卡上的数字与评估曲线上的数字对不上，且没人知道该信哪个。

指标本身为什么会说谎（`n <= k` 时 precision 不看排序、方差为零时 Spearman 是 0/0），
连同那两段解释一起搬到了契约层的模块 docstring 里。

## 留在这里的是 `Metric`

它是**一行 `eval_metric`**：带 `detail`、带 `gated`，形状由那张表和 `gate.py`
决定，与「怎么算一个秩相关」是两件事。契约层不该知道评估表长什么样。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from bluebower_contracts import (
    MIN_SPEARMAN_N,
    PrecisionAtK,
    average_ranks,
    precision_at_k,
    spearman,
)

__all__ = [
    "MIN_SPEARMAN_N",
    "Metric",
    "PrecisionAtK",
    "average_ranks",
    "precision_at_k",
    "spearman",
]


@dataclass(frozen=True, slots=True)
class Metric:
    """一条要落库的指标。`value is None` 表示算不出来 —— **那种指标不写库**，
    见 `harness.write_metrics`。空行与 0 分在图上长得一样，而它们不是一回事。"""

    name: str
    value: float | None
    detail: dict[str, Any] = field(default_factory=dict[str, Any])
    gated: bool = False
    """`gate.py` 是否拿它做回归门禁。退化的指标一律为 False。"""
