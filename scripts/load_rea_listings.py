"""把手动另存的 REA 页面解析结果写进 listing / listing_snapshot，并对齐偏好。

    uv run python scripts/load_rea_listings.py "C:\\path\\to\\saved-pages"

清掉种子里那批构造房源 —— 真实数据到位后它们只会污染看板。
偏好同时改成与实际搜索一致（Balwyn North / house / 3 房起），否则真实房源
会在 A 阶段硬过滤就被淘汰，一条也进不了图。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bluebower_memory import create_pool

sys.path.insert(0, str(Path(__file__).parent))
from parse_rea_saved import iter_listing_pages, parse_saved_page

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("load")

NOW = datetime.now(UTC)

# 与实际搜索条件一致：realestate.com.au/buy/property-house-with-3-bedrooms
# -size-500-800-between-1500000-2250000-in-balwyn+north
PREFERENCE = {
    "budget_max": 2_250_000,
    "budget_min": 1_500_000,
    "min_beds": 3,
    "min_baths": 1.0,
    "property_types": ["house"],  # 只做独立屋 —— VPSR 也只加载了 house 基线
    "target_suburbs": ["Balwyn North"],
    "min_land_size_sqm": 500,
    "blacklist_keywords": [],
    "weights": {"commute": 0.3, "land": 0.25, "condition": 0.25, "school": 0.2},
    "negative_constraints": ["临主干道", "高压线 200m 内", "无车位"],
    "notify_fit_threshold": 75,
    "notify_value_threshold": 70,
    "notify_score_delta": 10,
    "notify_cooldown_days": 7,
    "price_drop_pct": 0.05,
    "price_drop_abs_aud": 25_000,
}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()

    best = {}
    for page in iter_listing_pages(args.directory):
        for listing in parse_saved_page(page):
            prior = best.get(listing.source_id)
            if prior is None or len(listing.description or "") > len(prior.description or ""):
                best[listing.source_id] = listing
    log.info("解析出 %d 条房源", len(best))

    pool = await create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn, conn.transaction():
        # 顺序有讲究：外键指向 listing，先清引用方
        for table in ("listing_valuation", "research_report", "candidate_state",
                      "listing_embedding", "feedback", "watchlist",
                      "notification_state", "listing_snapshot", "listing"):
            await conn.execute(f"DELETE FROM {table}")
        log.info("清空旧房源（含构造的种子数据）")

        for listing in best.values():
            listing_id = f"rea-{listing.source_id}"
            # 挂牌时间未知 —— 保存日期作为下界，days_on_market 会偏小但不会瞎编
            first_seen = NOW - timedelta(days=1)
            await conn.execute(
                """INSERT INTO listing
                     (id, source, source_id, address, suburb, postcode, beds, baths,
                      carspaces, property_type, land_size_sqm, latitude, longitude,
                      status, first_seen_at, last_seen_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,NULL,NULL,$12,$13,$14)""",
                listing_id, listing.source, listing.source_id, listing.address,
                listing.suburb, listing.postcode, listing.beds, listing.baths,
                listing.carspaces, listing.property_type.value, listing.land_size_sqm,
                listing.status.value, first_seen, NOW,
            )
            await conn.execute(
                """INSERT INTO listing_snapshot
                     (listing_id, snapshot_at, asking_price, price_guide_text, status,
                      description, agency, auction_date, next_inspection_at, change_kind)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,NULL,NULL,'NEW')""",
                listing_id, first_seen, listing.asking_price, listing.price_guide_text,
                listing.status.value, listing.description, listing.agency,
            )

        # 偏好回拨 2 小时 —— staleness 查询有 10 分钟 debounce，用 now() 会查不到候选
        await conn.execute(
            "INSERT INTO user_preference (changed_at, payload) VALUES ($1, $2)",
            NOW - timedelta(hours=2), PREFERENCE,
        )

    async with pool.acquire() as conn:
        for row in await conn.fetch(
            """SELECT l.id, l.suburb, l.beds, l.land_size_sqm, s.asking_price,
                      s.price_guide_text, length(s.description) desc_len,
                      b.median_price
               FROM listing l
               JOIN LATERAL (SELECT * FROM listing_snapshot WHERE listing_id = l.id
                             ORDER BY snapshot_at DESC LIMIT 1) s ON TRUE
               LEFT JOIN LATERAL (SELECT median_price FROM market_baseline
                             WHERE suburb = l.suburb AND property_type = l.property_type
                             ORDER BY published_at DESC, quarter DESC LIMIT 1) b ON TRUE
               ORDER BY s.asking_price NULLS LAST"""
        ):
            delta = (
                f"{(row['asking_price'] - row['median_price']) / row['median_price'] * 100:+6.1f}%"
                if row["asking_price"] and row["median_price"] else "    —"
            )
            log.info(
                "  %-16s %-13s %d床 %ssqm  ask=%-10s vs median=%-10s %s  desc=%s",
                row["id"], row["suburb"], row["beds"], row["land_size_sqm"],
                f"{row['asking_price']:,}" if row["asking_price"] else "—",
                f"{row['median_price']:,}" if row["median_price"] else "—",
                delta, row["desc_len"] or 0,
            )
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
