"""维州政府 VPSR 解析 —— schema 自愈的载体。design.md §3.2。

**已核实的数据事实**（2026-08）：
  · Victorian Property Sales Report 由 Valuer-General Victoria 季度发布
    （3/6/9/12 月），suburb × property_type（house/unit/vacant land）的
    **中位价**，每次覆盖滚动 15 个月
  · 年度汇总：79 个 municipalities + suburb 级年度中位价，10 年跨度
  · 格式 **Excel (.XLS) / PDF，只有文件下载，无 API**
  · 授权 CC BY 4.0
  · **逐笔成交记录不公开** —— 走 LANDATA® 的 Property Sales Data 平台，
    依《Valuation of Land Act 1960》第 5(2) 条需申请 + 资质审核且收费

⚠️ 这直接影响 §5.4：季度数据公布的是**中位价**而非你关注那套房的成交价，
所以「成交价闭环」无法从政府数据自动回填。见 contracts/notification.py。

**为什么这里是合法且真实的自愈场景**：XLS 的列名/工作表名/表头行位置
在版本间会变（政府部门重组、报告改版）。这不是「爬虫被反爬打败」，而是
「数据源格式漂移」—— 可以正当地让模型读结构、重写解析逻辑、跑 golden fixture 验证。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
from bluebower_contracts import MarketBaseline, PropertyType

log = logging.getLogger(__name__)

VIC_SUBURB_COUNT_EXPECTED = 79
"""合理性规则之一：维州有 79 个 municipalities。数量严重偏离说明解析错了工作表。"""


@dataclass(frozen=True, slots=True)
class ParseResult:
    baselines: list[MarketBaseline]
    source_hash: str
    violations: list[str]

    @property
    def ok(self) -> bool:
        return not self.violations


# 当前已知的列名映射。**自愈修复循环产出的新映射会以 PR 形式追加到这里** ——
# 改代码只能开 PR，绝不自动修改生产代码（§3.2 护栏）。
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "suburb": ("Suburb", "SUBURB", "Locality", "Suburb/Locality"),
    "median_price": ("Median", "Median Price", "Median price", "MEDIAN"),
    "sale_count": ("Count", "Sales", "Number of sales", "Total sales"),
}


def _as_float(value: object) -> float:
    """polars 聚合结果 → float。非数值（说明解析到了错误的列）视为 0，交给合理性规则拦。"""
    return float(value) if isinstance(value, int | float) else 0.0


def _resolve_column(df: pl.DataFrame, logical: str) -> str | None:
    for candidate in COLUMN_ALIASES[logical]:
        if candidate in df.columns:
            return candidate
    return None


def parse_vpsr(
    path: Path,
    *,
    property_type: PropertyType,
    quarter: str,
    published_at: datetime | None = None,
) -> ParseResult:
    """解析一个 VPSR 工作表 → MarketBaseline 列表 + 违规清单。

    **违规不抛异常** —— 它是自愈修复循环的输入信号。调用方看到
    `result.ok is False` 就把 `violations` + 文件结构递给修复 agent。
    """
    published_at = published_at or datetime.now(UTC)
    source_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    violations: list[str] = []

    df = pl.read_excel(path)

    suburb_col = _resolve_column(df, "suburb")
    median_col = _resolve_column(df, "median_price")
    count_col = _resolve_column(df, "sale_count")

    if suburb_col is None:
        violations.append(f"no suburb column; got {df.columns}")
    if median_col is None:
        violations.append(f"no median price column; got {df.columns}")
    if violations:
        return ParseResult([], source_hash, violations)

    assert suburb_col and median_col

    rows = df.select(
        pl.col(suburb_col).cast(pl.Utf8).str.strip_chars().alias("suburb"),
        pl.col(median_col).cast(pl.Float64, strict=False).alias("median_price"),
        (
            pl.col(count_col).cast(pl.Int64, strict=False)
            if count_col
            else pl.lit(None, dtype=pl.Int64)
        ).alias("sale_count"),
    ).drop_nulls("suburb")

    # ── 合理性规则（§3.2）：schema 对了但内容荒谬也要拦住
    # polars 的 mean()/min() 返回宽联合类型（含 date / str / list），
    # 显式收窄到 float 而不是靠 `or 0.0` —— 后者对 str 结果会静默通过。
    non_null_ratio = _as_float(rows["median_price"].is_not_null().mean())
    if non_null_ratio < 0.8:
        violations.append(f"median non-null ratio {non_null_ratio:.2f} < 0.80")
    if _as_float(rows["median_price"].min()) <= 0:
        violations.append("median_price contains non-positive values")
    if len(rows) < 20:
        violations.append(f"only {len(rows)} suburb rows — likely wrong worksheet")

    baselines = [
        MarketBaseline(
            suburb=r["suburb"],
            property_type=property_type,
            quarter=quarter,
            median_price=int(r["median_price"]),
            sale_count=int(r["sale_count"]) if r["sale_count"] is not None else None,
            published_at=published_at,
        )
        for r in rows.iter_rows(named=True)
        if r["median_price"] and r["median_price"] > 0
    ]

    log.info("parsed %s: %d baselines, %d violations", path.name, len(baselines), len(violations))
    return ParseResult(baselines, source_hash, violations)
