"""把维州政府季度中位价文件写进 `market_baseline`。design.md §2 / §3.2。

    uv run python scripts/load_vpsr.py data/vic-sales-raw/median-house-q4-2025.xls
    uv run python scripts/load_vpsr.py <file> --property-type unit
    uv run python scripts/load_vpsr.py <file> --dry-run       # 只解析并报告，不写库

文件从 Valuer-General Victoria 的 Property Sales Report 页面手动下载（只有文件下载，
无 API；CC BY 4.0）。**下载后放在 `data/vic-sales-raw/`，那个目录连同 `*.xls` 都已
gitignore** —— 政府数据不进版本库，进 Blob。

## 这个脚本存在的理由

库里已经有 772 个 suburb × 5 个季度的真实基线，但**没有任何脚本能重现那次加载**：
`parse_vpsr` 此前调用点为零。也就是说下个季度数据发布时，没有可跑的命令 —— 而
`market_context()` 读的正是这张表，它同时是 divergence 的分母与四季度趋势的来源。
一份数据能用、但加载过程不可重复，是比「没有数据」更难发现的状态。

## 解析不过就不写

`parse_vpsr` 的违规清单不抛异常（它是自愈循环的输入信号）。这里的处置是**一行都不写**
并指向 `scripts/repair_vpsr.py`：格式漂移时写进去半张表，比不写更糟 ——
`market_context()` 会拿到一个能用但错的中位价，而 divergence 的每个数字都看着合理。

## 写是 upsert，不是 append

同一个季度会在多个文件里重复出现（一个文件覆盖滚动 5 个季度），而后发布的文件里的
数字可能被修订过。`ON CONFLICT DO UPDATE` 让重跑幂等，也让修订生效；
`published_at` 一起更新，`market_context()` 才知道这行有多新。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

from bluebower_collector import parse_vpsr
from bluebower_contracts import MarketBaseline, PropertyType
from bluebower_memory import create_pool

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("vpsr")

UPSERT_SQL = """
INSERT INTO market_baseline
    (suburb, property_type, quarter, median_price, sale_count, published_at)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (suburb, property_type, quarter) DO UPDATE
   SET median_price = EXCLUDED.median_price,
       sale_count   = COALESCE(EXCLUDED.sale_count, market_baseline.sale_count),
       published_at = EXCLUDED.published_at
-- 返回 xmax = 0 表示这行是新插入的；非 0 表示更新了已有行。
-- 分开数这两个数字，是因为「新季度落地」与「旧数字被修订」对读的人是两件事。
RETURNING (xmax = 0) AS inserted
"""


def baseline_rows(baselines: list[MarketBaseline]) -> list[tuple[Any, ...]]:
    """契约对象 → SQL 参数元组。纯函数，好测。

    `property_type` 取 `.value` 而不是枚举本身：asyncpg 不认 Python 枚举，
    传进去会得到 `invalid input for query argument`（而不是一个类型错误）。
    """
    return [
        (
            b.suburb,
            b.property_type.value,
            b.quarter,
            b.median_price,
            b.sale_count,
            b.published_at,
        )
        for b in baselines
    ]


async def upsert(conn: Any, rows: list[tuple[Any, ...]]) -> tuple[int, int]:
    """写入并返回 (新增, 更新)。逐行 upsert —— 776 行，一次加载，不值得为它上 COPY。"""
    inserted = 0
    for row in rows:
        is_new = await conn.fetchval(UPSERT_SQL, *row)
        inserted += 1 if is_new else 0
    return inserted, len(rows) - inserted


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="VPSR 的 .xls / .xlsx")
    parser.add_argument("--property-type", default="house", choices=[t.value for t in PropertyType])
    parser.add_argument("--quarter", default=None, help="只写某一个季度，如 2025Q4；默认全要")
    parser.add_argument("--dry-run", action="store_true", help="解析并报告，不写库")
    return parser.parse_args()


async def main() -> int:
    args = parse_args()
    if not args.path.exists():
        log.error("文件不存在：%s", args.path)
        return 2

    result = parse_vpsr(
        args.path, property_type=PropertyType(args.property_type), quarter=args.quarter
    )
    log.info(
        "解析 %s：%d 行基线，覆盖 %s",
        args.path.name,
        len(result.baselines),
        ", ".join(result.quarters) or "（无）",
    )

    if not result.ok:
        log.error("格式校验没过，**一行都不写**：")
        for violation in result.violations:
            log.error("  · %s", violation)
        log.error("下一步：uv run python scripts/repair_vpsr.py %s", args.path)
        return 1

    suburbs = len({b.suburb for b in result.baselines})
    log.info("source_hash=%s，%d 个 suburb", result.source_hash, suburbs)

    if args.dry_run:
        for sample in result.baselines[:3]:
            log.info(
                "  样本 %s / %s / %s = %s",
                sample.suburb,
                sample.property_type.value,
                sample.quarter,
                f"{sample.median_price:,}",
            )
        log.info("--dry-run：不写库")
        return 0

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn, conn.transaction():
            # 一个事务：格式对但中途连接断掉时，不留下半张表
            inserted, updated = await upsert(conn, baseline_rows(result.baselines))
    finally:
        await pool.close()

    log.info("写入完成：新增 %d 行，更新 %d 行", inserted, updated)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
