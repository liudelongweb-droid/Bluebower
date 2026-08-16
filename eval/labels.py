"""Golden set —— 人工标签的加载与校验。design.md §7。

## 两轴的标签来源不同

    fit         1–10 主观评分     只有你知道「多符合我的偏好」
    sold_price  真实成交价       市场裁决「这个价合不合理」

value 轴刻意**不是**一个 1–10 的评分。凭感觉给价格打分是把它当成偏好，而它不是 ——
那是你手里私有信息最少的一轴。让模型打分更糟：`value_score` 本来就是模型产出的，
标签也归模型的话，`precision_at_10_value` 测的是模型与自己一致，很高、很稳、
毫无信息。

⚠️ `sold_price` **不能自动回填**：维州政府只发布 suburb 中位价，不发布逐笔成交。
现在是成交后手工录，口子留着等逐笔数据源。

## 两个来源，同一个形状

    load_from_db()    卡片上标的那些 —— **真相在这里**
    load_golden()     TOML 快照 —— git 里可 diff、可评审、可恢复

两者都产出 `GoldenSet`，所以 `metrics` 与 `harness` 不关心标签从哪来。留两条路
是因为它们回答不同的问题：数据库让标注这件事**发生**（就在看房源的时候），
文件让标注这件事**可审计**（一次误删不至于无法恢复）。

## 为什么 fit 是 1–10 而不是 0–100

五档是人能稳定复现的粒度。给一百档你会写下 72、75、78，而两周后重标同一批会给
68、80、73 —— 那些差不是信号，但 Spearman 会把它们当信号。
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bluebower_contracts import FIT_MAX, FIT_MIN, FIT_RELEVANT

GOLDEN_DIR = Path(__file__).parent / "golden"
DEFAULT_GOLDEN = GOLDEN_DIR / "valuation.toml"

UNLABELLED = 0
"""TOML 里 `fit = 0` 表示**还没标**，不是「最差」。

用 0 而不是省略键：省略会让「我看过但拿不定主意」和「我还没看到这一条」长得
一样，而快照是自动生成的，未标注项一定存在。0 在文件里刺眼，容易扫出来。
数据库那条路用 `NULL`，语义相同。
"""


@dataclass(frozen=True, slots=True)
class Label:
    listing_id: str
    address: str
    """只为可读性 —— 校验时不比对它，中介改标题不该让标签失效。"""
    fit: int | None
    sold_price: int | None
    subset: str
    note: str = ""

    @property
    def has_fit(self) -> bool:
        return self.fit is not None


@dataclass(frozen=True, slots=True)
class GoldenSet:
    labels: list[Label]
    source: str

    def subset(self, name: str | None) -> GoldenSet:
        """按子集筛选。`None` = 全部。

        `smoke` 是 PR 上跑的那十来条，`full` 是 merge 之后跑的全量 —— 分层是为了
        控制真金白银的花费（§7 Prompt CI），不是为了跑得快。
        """
        if name is None:
            return self
        return GoldenSet([label for label in self.labels if label.subset == name], self.source)

    def with_fit(self) -> list[Label]:
        """标了 fit 的。**没标的丢掉而不是当 0 处理** —— 当 0 会把「没标」变成
        「最差」，指标于是随标注进度而不是模型质量变化。"""
        return [label for label in self.labels if label.has_fit]

    def with_sold_price(self) -> list[Label]:
        """录了成交价的。value 轴的分母 —— 它通常远小于 fit 轴的，
        因为房子得先卖掉。两轴的覆盖率必须分开报。"""
        return [label for label in self.labels if label.sold_price is not None]

    def fit_relevant_ids(self) -> set[str]:
        """fit ≥ `FIT_RELEVANT` 的 —— precision@k 的分子数的就是它。"""
        return {label.listing_id for label in self.with_fit() if (label.fit or 0) >= FIT_RELEVANT}

    def by_id(self) -> dict[str, Label]:
        return {label.listing_id: label for label in self.labels}


class GoldenSetError(ValueError):
    """标签有问题。**加载期就抛，不要带着坏标签往下算** —— 一个越界的 7 分会
    静默改变 precision 的分子，而没有任何下游会发现。"""


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise GoldenSetError(message)


def _validate(listing_id: str, fit: int | None, sold_price: int | None, where: str) -> None:
    _check(
        fit is None or FIT_MIN <= fit <= FIT_MAX,
        f"{where}: {listing_id} has fit={fit}, expected {FIT_MIN}–{FIT_MAX} or unlabelled",
    )
    _check(
        sold_price is None or sold_price > 0,
        f"{where}: {listing_id} has sold_price={sold_price}, expected a positive amount",
    )


# ══════════════════════════════════════════ 数据库（真相）

SMOKE_SIZE = 10
"""从数据库读时，前 N 条（按 listing_id 稳定排序）算 smoke 子集。

⚠️ 稳定排序而不是随机：smoke 与 full 各自的曲线需要连续性，每次换一批候选会让
门禁拿不同的房源集互相比较。
"""


async def load_from_db(conn: Any) -> GoldenSet:
    """从 `listing_label` 读。**这是标签的真相** —— TOML 是它的快照。"""
    rows = await conn.fetch(
        """
        SELECT lab.listing_id, l.address, lab.fit, lab.sold_price, lab.note
        FROM listing_label lab
        JOIN listing l ON l.id = lab.listing_id
        ORDER BY lab.listing_id
        """
    )
    labels: list[Label] = []
    for i, row in enumerate(rows):
        _validate(row["listing_id"], row["fit"], row["sold_price"], "listing_label")
        labels.append(
            Label(
                listing_id=row["listing_id"],
                address=row["address"],
                fit=row["fit"],
                sold_price=row["sold_price"],
                subset="smoke" if i < SMOKE_SIZE else "full",
                note=row["note"] or "",
            )
        )
    return GoldenSet(labels, "listing_label")


# ══════════════════════════════════════════ TOML（快照）


def load_golden(path: Path | None = None) -> GoldenSet:
    """读并校验 TOML 快照。

    校验在这里做完，因为下游全是算术 —— 算术不会拒绝一个 7 分或一个重复条目，
    它只会给出一个错的、看起来正常的结果。
    """
    source = path or DEFAULT_GOLDEN
    _check(
        source.exists(),
        f"golden snapshot not found at {source} — run scripts/export_golden_set.py",
    )

    with source.open("rb") as handle:
        raw = tomllib.load(handle)

    subsets = set(raw.get("subsets", ["smoke", "full"]))
    entries = raw.get("listing", [])
    _check(bool(entries), f"{source} has no [[listing]] entries")

    labels: list[Label] = []
    seen: set[str] = set()
    for i, entry in enumerate(entries):
        listing_id = str(entry.get("listing_id", "")).strip()
        _check(bool(listing_id), f"{source} entry #{i + 1} has no listing_id")
        _check(listing_id not in seen, f"{source}: duplicate listing_id {listing_id!r}")
        seen.add(listing_id)

        subset = str(entry.get("subset", "full"))
        _check(
            subset in subsets,
            f"{source}: {listing_id} has subset {subset!r}, expected one of {sorted(subsets)}",
        )

        raw_fit = int(entry.get("fit", UNLABELLED))
        fit = None if raw_fit == UNLABELLED else raw_fit
        raw_sold = int(entry.get("sold_price", 0))
        sold_price = None if raw_sold == 0 else raw_sold
        _validate(listing_id, fit, sold_price, str(source))

        labels.append(
            Label(
                listing_id=listing_id,
                address=str(entry.get("address", "")),
                fit=fit,
                sold_price=sold_price,
                subset=subset,
                note=str(entry.get("note", "")),
            )
        )
    return GoldenSet(labels, str(source))


def coverage(labelled: list[Label], scored_ids: Iterable[str]) -> tuple[int, int]:
    """`(有分数的条数, 已标注条数)`。

    两者不等是最常见的「指标突然变好」的原因：一批房源下架后不再被评分，于是
    悄悄退出了分母。这个比值必须与指标一起看，**且两轴各算各的** —— value 轴的
    分母是「卖掉了的」，通常远小于 fit 轴。
    """
    have = set(scored_ids)
    return sum(1 for label in labelled if label.listing_id in have), len(labelled)
