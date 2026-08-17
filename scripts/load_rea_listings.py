"""把手动另存的 REA 页面解析结果写进 listing / listing_snapshot，并对齐偏好。

    uv run python scripts/load_rea_listings.py "C:\\path\\to\\saved-pages"

清掉种子里那批构造房源 —— 真实数据到位后它们只会污染看板。
偏好同时改成与实际搜索一致（house / 3 房起 / 380sqm 起），否则真实房源
会在 A 阶段硬过滤就被淘汰，一条也进不了图。

土地面积缺失时用 Vicmap 地籍补全（见 `_enrich_land_size`）—— REA 的
`propertySizes.land` 实测 6 条里缺 1 条，而它是 `land` 准则的输入。

suburb 一条目前**不参与过滤**（`target_suburbs` 为空列表）：候选已跨
Balwyn North / Malvern East / Mont Albert North 三区，锁死单一 suburb 会把
一半主房源在 A 阶段挡掉。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from anthropic import AsyncAnthropic
from bluebower_collector import find_parcels
from bluebower_contracts import NormalizedListing
from bluebower_memory import create_pool
from bluebower_telemetry import InstrumentedAnthropic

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
    # 暂不按 suburb 过滤。**空列表才是「全部放行」** —— `passes_hard_filter` 里是
    # `if pref.target_suburbs and ...`，空列表直接短路掉这一条。
    # ⚠️ 别写成 ["all"]：那会被当作一个字面 suburb 名去比对，结果是一条都过不了。
    "target_suburbs": [],
    # 心理阈值是 400，这里留 20sqm buffer：地块面积由地籍多边形反算，与官方登记值
    # 本就有零点几个百分点的出入（57 Relowe 实测 399 / PropTrack 报 400）。
    # 卡在 400 会让边界房源随数据更新在 PASS/FAIL 间无声横跳。
    "min_land_size_sqm": 380,
    "blacklist_keywords": [],
    "weights": {"commute": 0.3, "land": 0.25, "condition": 0.25, "school": 0.2},
    # ⚠️ 会被插进 Valuation 的 system 前缀 —— 是 prompt 文本，必须英文（CLAUDE.md 语言规则）。
    # 原先还有一条「高压线 200m 内」，已删：没有能对齐到房源坐标的公开高压线走廊
    # GIS 数据，中介也绝不会在描述里写，模型对它只能幻觉 —— 留着只往 fit_score 注噪音。
    "negative_constraints": ["fronts a main road", "no off-street parking"],
    "notify_fit_threshold": 75,
    "notify_value_threshold": 70,
    "notify_score_delta": 10,
    "notify_cooldown_days": 7,
    "price_drop_pct": 0.05,
    "price_drop_abs_aud": 25_000,
}


LAND_SIZE_DISAGREEMENT = 0.05
"""地籍反算与中介标注的差异超过这个比例就值得看一眼。

正常出入在 0.5% 以内（实测 5 条对照里 4 条如此）。超过 5% 通常意味着房产跨了
多个地块，或者中介标的是建筑面积 —— 两种都会让 `land` 准则的输入失真。
"""


async def _enrich_land_size(best: dict[str, NormalizedListing]) -> None:
    """用 Vicmap 地籍补 REA 缺失的土地面积，并交叉校验已有的那些。

    **只补不覆盖**：Vicmap 是权威登记数据，但它的单位是「地块」，而 REA 标注的是
    「这套房子的土地」—— 一套房产跨多个地块时两者本就不该相等。缺失时用地籍值
    显然更好；已有值时保留原值并把差异记进日志，而不是替人做决定。
    """
    points = {
        sid: (listing.latitude, listing.longitude)
        for sid, listing in best.items()
        if listing.latitude is not None and listing.longitude is not None
    }
    if not points:
        log.warning("没有任何房源带坐标 —— 跳过地籍补全")
        return

    async with httpx.AsyncClient() as client:
        parcels = await find_parcels(client, points)
    log.info("Vicmap 地籍命中 %d/%d", len(parcels), len(points))

    for sid, parcel in parcels.items():
        listing = best[sid]
        if listing.land_size_sqm is None:
            best[sid] = listing.model_copy(update={"land_size_sqm": parcel.area_sqm})
            log.info(
                "  补全 %s: %d sqm (SPI %s)", listing.address[:40], parcel.area_sqm, parcel.spi
            )
        elif (
            abs(parcel.area_sqm - listing.land_size_sqm) / listing.land_size_sqm
            > LAND_SIZE_DISAGREEMENT
        ):
            log.warning(
                "  %s: 中介标 %d sqm，地籍 %d sqm —— 差异 %.1f%%，保留中介值",
                listing.address[:40],
                listing.land_size_sqm,
                parcel.area_sqm,
                (parcel.area_sqm - listing.land_size_sqm) / listing.land_size_sqm * 100,
            )


async def _fill_gaps(best: dict[str, NormalizedListing]) -> None:
    """结构化字段仍缺的，交给归一化调用从散文里补（§3.2）。

    **排在地籍补全之后**：Vicmap 是权威登记数据，能确定性地拿到就不该去问模型。
    这条顺序也是 §3.2「确定性部分不需要 agent」的直接落法 —— 模型只处理确定性
    手段处理不了的剩余部分。

    三条守卫（不覆盖、引文必须逐字在原文里、取值要落在合理区间）在
    `collector.normalize.apply_fills` 里，被拒的条目会打进日志。
    """
    from bluebower_collector import fill_gaps, missing_fields

    pending = {sid: listing for sid, listing in best.items() if missing_fields(listing)}
    if not pending:
        log.info("没有需要补的字段 —— 跳过归一化调用")
        return

    client = InstrumentedAnthropic(AsyncAnthropic())
    for sid, listing in pending.items():
        outcome = await fill_gaps(listing, client=client)
        best[sid] = outcome.listing
        for fill in outcome.accepted:
            log.info(
                "  补 %s: %s=%s（依据「%s」）",
                listing.address[:32],
                fill.field,
                fill.value,
                fill.quote[:60],
            )
        for fill, reason in outcome.rejected:
            log.warning(
                "  丢弃 %s: %s=%s —— %s", listing.address[:32], fill.field, fill.value, reason
            )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--no-model",
        action="store_true",
        help="跳过归一化补空（§3.2）——  只用页面 JSON 与地籍数据",
    )
    args = parser.parse_args()

    best: dict[str, NormalizedListing] = {}
    skipped_related = 0
    for page in iter_listing_pages(args.directory):
        for listing in parse_saved_page(page):
            # **只收主房源。**
            #
            # `relatedListings` 是 REA 的**推荐位** —— 站内导流的商业行为，不是市场
            # 可比样本。它凭什么把这几套排在一起，我们不知道也不该假设。
            #
            # 数据上它们也确实是存根：没有描述、没有 geocode、没有
            # `price.information`。Valuation 靠描述判 semantic 准则与 red flags，
            # 地理类准则靠坐标，而市场基线走的是 `market_baseline`（VPSR），
            # 根本不查 listing 表 —— 三条路它都喂不上。
            #
            # 收进来的代价是实打实的：它们在 commute / school / price 上全判不了，
            # 于是退出归一化分母、躲掉这三条准则的扣分，反而**排到真实房源前面** ——
            # 实测 541 Waverley 以 40% 覆盖率拿到 87.5 分登顶。
            if not listing.description:
                skipped_related += 1
                continue
            prior = best.get(listing.source_id)
            if prior is None or len(listing.description or "") > len(prior.description or ""):
                best[listing.source_id] = listing
    log.info("解析出 %d 条主房源（跳过 %d 条 related 存根）", len(best), skipped_related)
    await _enrich_land_size(best)
    if not args.no_model:
        await _fill_gaps(best)

    pool = await create_pool(os.environ["DATABASE_URL"])
    async with pool.acquire() as conn, conn.transaction():
        # 顺序有讲究：外键指向 listing，先清引用方。
        # ⚠️ 新增带 FK 的表时必须同步加进这个列表 —— `criterion_assessment` 就是
        # 漏了一次，重跑时报 ForeignKeyViolationError 而不是无声出错，算是走运。
        for table in (
            "criterion_assessment",
            "listing_valuation",
            "research_report",
            "candidate_state",
            "listing_embedding",
            "feedback",
            "watchlist",
            "notification_state",
            "listing_snapshot",
            "listing",
        ):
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
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)""",
                listing_id,
                listing.source,
                listing.source_id,
                listing.address,
                listing.suburb,
                listing.postcode,
                listing.beds,
                listing.baths,
                listing.carspaces,
                listing.property_type.value,
                listing.land_size_sqm,
                # 坐标原先写死 NULL，proximity / within_zone 两类准则因此完全无法判定。
                # 只有主房源带 geocode，related 条目为 NULL —— 列可空正是为此。
                listing.latitude,
                listing.longitude,
                listing.status.value,
                first_seen,
                NOW,
            )
            await conn.execute(
                """INSERT INTO listing_snapshot
                     (listing_id, snapshot_at, asking_price, price_guide_text, status,
                      description, image_templates, floorplan_templates, agency,
                      auction_date, next_inspection_at, change_kind)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,NULL,NULL,'NEW')""",
                listing_id,
                first_seen,
                listing.asking_price,
                listing.price_guide_text,
                listing.status.value,
                listing.description,
                # 直接传 list —— `create_pool` 已在连接上注册了 jsonb encoder。
                # 这里再 json.dumps 一次会把整个数组存成一个 JSON **字符串**，
                # 读出来是 str 而不是 list，且不报错。
                listing.image_templates,
                listing.floorplan_templates,
                listing.agency,
            )

        # 偏好回拨 2 小时 —— staleness 查询有 10 分钟 debounce，用 now() 会查不到候选
        await conn.execute(
            "INSERT INTO user_preference (changed_at, payload) VALUES ($1, $2)",
            NOW - timedelta(hours=2),
            PREFERENCE,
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
                if row["asking_price"] and row["median_price"]
                else "    —"
            )
            log.info(
                "  %-16s %-13s %d床 %ssqm  ask=%-10s vs median=%-10s %s  desc=%s",
                row["id"],
                row["suburb"],
                row["beds"],
                row["land_size_sqm"],
                f"{row['asking_price']:,}" if row["asking_price"] else "—",
                f"{row['median_price']:,}" if row["median_price"] else "—",
                delta,
                row["desc_len"] or 0,
            )
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
