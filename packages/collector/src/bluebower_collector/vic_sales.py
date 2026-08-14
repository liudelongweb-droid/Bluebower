"""维州政府 VPSR 解析 —— schema 自愈的载体。design.md §3.2。

**已核实的数据事实**（2026-08，对着 `median-house-q4-2025.xls` 实测）：
  · Victorian Property Sales Report 由 Valuer-General Victoria 季度发布
    （3/6/9/12 月），suburb × property_type（house/unit/vacant land）的中位价
  · **一个文件覆盖滚动 15 个月 = 5 个季度**，不是一个季度
  · 776 个 suburb 行（79 是**市政区**数量，不是 suburb 数量 —— 别拿它做校验）
  · 格式 **Excel (.XLS) / PDF，只有文件下载，无 API**；授权 CC BY 4.0
  · **逐笔成交记录不公开** —— 走 LANDATA® 的 Property Sales Data 平台，
    依《Valuation of Land Act 1960》第 5(2) 条需申请 + 资质审核且收费

⚠️ 这直接影响 §5.4：季度数据公布的是**中位价**而非你关注那套房的成交价，
所以「成交价闭环」无法从政府数据自动回填。见 contracts/notification.py。

**真实文件的形状（决定了解析策略）**：

    row0:  ·        Oct-Dec   ·   Jan-Mar   ·   ...   No. of Sales  Change (%)
    row1:  ·        2024      ·   2025      ·   ...   2025          ... to
    row2:  ·        ·         ·   ·         ·   ...   ·             Oct-Dec 2025
    row3:  ABBOTSFORD  1240000    1310000       ...   22            3.9
             ↑           ↑          ↑
          Locality   季度中位价（列名为空，只能靠位置）

**为什么不能用列名别名表**：中位价列在源文件里**没有列名** —— 期间标签分散在
两三行表头里，读进来变成 `__UNNAMED__N`。按列名匹配的策略对这个形状永远失败
（实测：`no median price column`）。所以这里改为**读表头块、建立期间标签→列索引
的映射**，别名表只保留给 suburb 列（`Locality` / `Suburb` 那一列确实有名字）。

**为什么这里是合法且真实的自愈场景**：XLS 的表头行数、期间标签写法、工作表名
在版本间会变（部门重组、报告改版）。这不是「爬虫被反爬打败」，而是「数据源格式
漂移」—— 可以正当地让模型读结构、重写解析逻辑、跑 golden fixture 验证。
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
from bluebower_contracts import MarketBaseline, PropertyType

log = logging.getLogger(__name__)

SUBURB_ROW_RANGE = (200, 1200)
"""合理性规则：VPSR 的 suburb 行数在数百量级（实测 776）。

⚠️ 曾经这里是 `VIC_SUBURB_COUNT_EXPECTED = 79`，那个数字是**市政区**数量，
不是 suburb 数量，而且从没被任何代码引用过。落在这个区间外说明解析到了
错误的工作表或表头行定位错了。
"""

HEADER_SCAN_ROWS = 8
"""表头块最多占几行 —— 超过这个行数还没找到 suburb 列就判定文件结构不认识。"""

SUBURB_HEADER_ALIASES = ("locality", "suburb", "suburb/locality")
"""suburb 列**有**列名，别名匹配对它仍然有效。中位价列没有，见模块 docstring。"""

_MONTH_TO_QUARTER = {
    "jan-mar": "Q1",
    "apr-jun": "Q2",
    "jul-sep": "Q3",
    "oct-dec": "Q4",
}
_PERIOD_RE = re.compile(r"(jan-mar|apr-jun|jul-sep|oct-dec)\s*(\d{4})", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ParseResult:
    baselines: list[MarketBaseline]
    source_hash: str
    violations: list[str]
    quarters: list[str]
    """文件里实际发现的季度，如 ['2024Q4', '2025Q1', ...]。调用方据此知道拿到了什么。"""

    @property
    def ok(self) -> bool:
        return not self.violations


def _norm(cell: object) -> str:
    return str(cell).strip() if cell is not None else ""


def _to_quarter(label: str) -> str | None:
    """'Oct-Dec 2025' → '2025Q4'。认不出返回 None。"""
    m = _PERIOD_RE.search(label)
    if not m:
        return None
    return f"{m.group(2)}{_MONTH_TO_QUARTER[m.group(1).lower()]}"


def _to_int(cell: object) -> int | None:
    """源文件的数值是**字符串**，还可能带千分位、脚注标记或空白。"""
    text = _norm(cell).replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        value = int(float(text))
    except ValueError:
        return None
    return value if value > 0 else None


def _locate_header(grid: pl.DataFrame) -> tuple[int, int] | None:
    """找到 (suburb 列索引, 数据起始行)。

    表头是多行的，且期间标签分散在其中；判据是「某个单元格是 suburb 别名，
    且它下方出现连续的非空文本」。返回 None 表示不认识这个结构。
    """
    for row_idx in range(min(HEADER_SCAN_ROWS, grid.height)):
        for col_idx in range(grid.width):
            if _norm(grid[row_idx, col_idx]).lower() in SUBURB_HEADER_ALIASES:
                # 表头之后第一行非空 suburb 即数据起点
                for probe in range(row_idx + 1, min(row_idx + HEADER_SCAN_ROWS, grid.height)):
                    if _norm(grid[probe, col_idx]):
                        return col_idx, probe
    return None


def _map_periods(grid: pl.DataFrame, header_rows: range) -> dict[int, str]:
    """列索引 → 季度。把表头块里同一列的几行文本拼起来再解析。

    源文件把 'Oct-Dec' 和 '2025' 拆在相邻两行，所以必须纵向拼接才认得出。
    """
    periods: dict[int, str] = {}
    for col_idx in range(grid.width):
        joined = " ".join(_norm(grid[r, col_idx]) for r in header_rows).strip()
        if not joined:
            continue
        # 'No. of Sales' / 'Change (%)' 这类列也可能含期间标签 —— 跳过它们，
        # 只有纯期间标签的列才是中位价列。
        if re.search(r"sales|change|%|to\b", joined, re.IGNORECASE):
            continue
        if quarter := _to_quarter(joined):
            periods[col_idx] = quarter
    return periods


def parse_vpsr(
    path: Path,
    *,
    property_type: PropertyType,
    quarter: str | None = None,
    published_at: datetime | None = None,
) -> ParseResult:
    """解析一个 VPSR 文件 → **全部季度**的 MarketBaseline + 违规清单。

    `quarter` 现在是**可选过滤器**而不是必填标注 —— 一个文件覆盖 5 个季度，
    默认全要（`market_context()` 正好查最近 5 行算四季度趋势，一次下载填满）。

    **违规不抛异常** —— 它是自愈修复循环的输入信号。调用方看到
    `result.ok is False` 就把 `violations` + 文件结构递给修复 agent。
    """
    published_at = published_at or datetime.now(UTC)
    source_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    violations: list[str] = []

    # has_header=False：表头是多行的，交给 _locate_header 自己找，
    # 不能让 polars 把第一行当列名（那会把期间标签冲进数据区）。
    grid = pl.read_excel(path, has_header=False)

    located = _locate_header(grid)
    if located is None:
        return ParseResult(
            [],
            source_hash,
            [f"no suburb column in first {HEADER_SCAN_ROWS} rows; shape={grid.shape}"],
            [],
        )
    suburb_col, first_data_row = located

    periods = _map_periods(grid, range(first_data_row))
    if not periods:
        return ParseResult(
            [],
            source_hash,
            [f"no period columns recognised in header rows 0..{first_data_row - 1}"],
            [],
        )

    wanted = {c: q for c, q in periods.items() if quarter is None or q == quarter}
    if not wanted:
        return ParseResult(
            [],
            source_hash,
            [f"quarter {quarter!r} not in file; available={sorted(set(periods.values()))}"],
            sorted(set(periods.values())),
        )

    baselines: list[MarketBaseline] = []
    suburb_rows = 0
    for row_idx in range(first_data_row, grid.height):
        suburb = _norm(grid[row_idx, suburb_col])
        if not suburb:
            continue
        suburb_rows += 1
        for col_idx, quarter_label in wanted.items():
            median = _to_int(grid[row_idx, col_idx])
            if median is None:
                continue
            baselines.append(
                MarketBaseline(
                    suburb=suburb.title(),  # 源文件是全大写 'ABBOTSFORD'
                    property_type=property_type,
                    quarter=quarter_label,
                    median_price=median,
                    sale_count=None,  # 成交笔数只有最新季度有，不按季度拆
                    published_at=published_at,
                )
            )

    # ── 合理性规则（§3.2）：schema 对了但内容荒谬也要拦住
    low, high = SUBURB_ROW_RANGE
    if not low <= suburb_rows <= high:
        violations.append(f"{suburb_rows} suburb rows outside expected {low}..{high}")
    if not baselines:
        violations.append("no positive median values parsed")
    else:
        coverage = len(baselines) / (suburb_rows * len(wanted))
        if coverage < 0.5:
            violations.append(f"median coverage {coverage:.2f} < 0.50 — likely wrong columns")

    log.info(
        "parsed %s: %d baselines across %d quarters (%d suburbs), %d violations",
        path.name,
        len(baselines),
        len(wanted),
        suburb_rows,
        len(violations),
    )
    return ParseResult(baselines, source_hash, violations, sorted(set(wanted.values())))
