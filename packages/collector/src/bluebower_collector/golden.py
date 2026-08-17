"""VPSR 解析的 golden 集。design.md §3.2「跑 golden fixture 验证」。

每个 fixture 是一份**网格快照 + 期望**，不是一个 .xls：见 vic_sales.py 里
「为什么解析在网格上做」。快照进 git 的直接后果是修复循环可以在没有任何外部
文件的情况下跑完，测试也不需要造 Excel。

## 为什么漂移样本不在 golden 集里

`vpsr_2026q1_house_drifted` 是修复循环的**输入**，不是它的判据。把它放进
golden 集，等于在修复开始之前就宣布「这个格式是我们支持的」—— 而它是否支持
正是这次修复要证明的事。它进 golden 集的时机是人把补丁合进来之后，那一步在
PR 里是一行改动，且**应该由人做**。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any

from bluebower_contracts import PropertyType

from .vic_sales import Grid, ParseResult

GOLDEN_NAMES: tuple[str, ...] = (
    "vpsr_2025q4_house",
    "vpsr_2024q3_house_legacy",
)
"""必须全过的历史格式。**只修新格式而把旧的改坏，只有这一层能拦住** ——
旧文件不会再被解析一遍，指标上永远看不出来。"""

DRIFT_SAMPLE_NAME = "vpsr_2026q1_house_drifted"
"""内置的漂移样本。没有真实的新文件时，修复循环用它演示与自测。"""


@dataclass(frozen=True, slots=True)
class SpotCheck:
    suburb: str
    quarter: str
    median_price: int


@dataclass(frozen=True, slots=True)
class GoldenGrid:
    """一份格式快照，连同「解析对了长什么样」。"""

    name: str
    note: str
    property_type: PropertyType
    rows: Grid
    expected_quarters: list[str]
    expected_suburb_rows: int
    min_baselines: int
    spot_checks: list[SpotCheck]

    def complaints(self, result: ParseResult) -> list[str]:
        """解析结果与期望的差距。空列表 = 这一份过了。

        **逐条给具体差异而不是一个布尔值** —— 这些字符串会原样回到模型手里，
        「expected quarter 2026Q1, got 2026Q3」能改，「fixture failed」不能。
        """
        if result.violations:
            return list(result.violations)

        complaints: list[str] = []
        if result.quarters != sorted(self.expected_quarters):
            complaints.append(
                f"quarters {result.quarters} != expected {sorted(self.expected_quarters)}"
            )

        suburbs = {b.suburb for b in result.baselines}
        if len(suburbs) != self.expected_suburb_rows:
            complaints.append(
                f"{len(suburbs)} suburbs parsed, expected {self.expected_suburb_rows}"
            )
        if len(result.baselines) < self.min_baselines:
            complaints.append(
                f"{len(result.baselines)} baselines, expected at least {self.min_baselines}"
            )

        # 列映射错位是最容易蒙混过关的错法：行数、季度数、覆盖率可以全对，
        # 只是每个季度都读了隔壁那一列。抽查具体单元格是唯一能抓到它的判据。
        indexed = {(b.suburb, b.quarter): b.median_price for b in result.baselines}
        for check in self.spot_checks:
            actual = indexed.get((check.suburb, check.quarter))
            if actual != check.median_price:
                complaints.append(
                    f"{check.suburb} {check.quarter}: got {actual}, expected {check.median_price}"
                )
        return complaints


def load_golden(name: str) -> GoldenGrid:
    """按名字读一份快照。名字不带 `.json`。"""
    text = (resources.files(__package__) / "golden" / f"{name}.json").read_text(encoding="utf-8")
    payload: dict[str, Any] = json.loads(text)
    return GoldenGrid(
        name=str(payload["name"]),
        note=str(payload["note"]),
        property_type=PropertyType(payload["property_type"]),
        rows=[[str(cell) for cell in row] for row in payload["rows"]],
        expected_quarters=[str(q) for q in payload["expected_quarters"]],
        expected_suburb_rows=int(payload["expected_suburb_rows"]),
        min_baselines=int(payload["min_baselines"]),
        spot_checks=[
            SpotCheck(
                suburb=str(c["suburb"]),
                quarter=str(c["quarter"]),
                median_price=int(c["median_price"]),
            )
            for c in payload["spot_checks"]
        ],
    )


def golden_set() -> list[GoldenGrid]:
    """必须全过的那些。顺序固定，验证报告才能逐次对比。"""
    return [load_golden(name) for name in GOLDEN_NAMES]
