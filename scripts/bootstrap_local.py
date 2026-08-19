"""本地建表 + 种子数据 —— 让 graph 那条路能真的跑起来。

    uv run python scripts/bootstrap_local.py
    uv run python scripts/bootstrap_local.py --drop     # 先清空再建

建表走 **`alembic upgrade head`**，和 `deploy.yml` 的 migrate job 是同一条路径 ——
本地验过的建表逻辑就是生产要跑的那一套，不存在"本地 create_all、生产 alembic"
那种两套实现的漂移。扩展（vector / cube / earthdistance）也在迁移里，不在这里。

这个脚本只负责 **alembic 之外**的部分：种子数据与队列表。

**种子数据是必须的，不是可选的。** 启动路径上有三处会直接抛 LookupError：

    repo.current_preference()  → "no user_preference row — seed one before running"
    repo.current_rubric()      → "no valuation_rubric row — seed one before running"
    repo.market_context()      → "no market baseline for {suburb}/{type}"

⚠️ **`user_preference.changed_at` 必须在 10 分钟以前。** staleness.py 的失效查询有
`p.changed_at < now() - $1::interval` 的 debounce 条件（§5.1.1，防滑块拖动重复计费）——
种子若用 now()，`find_stale` 返回空集，整轮跑完一个候选都不处理，且**不报任何错**。
这里统一回拨 2 小时。

房源数据是构造的：没有 Domain API 采集器、没有 diff 引擎，`listing` /
`listing_snapshot` 目前只能手工塞。6 条足够走完整条 graph 且不会烧穿 $5 预算上限。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import pathlib
from datetime import UTC, date, datetime, timedelta

import asyncpg
from alembic import command
from alembic.config import Config
from bluebower_memory import PostgresQueue, create_pool

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("bootstrap")

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

ALEMBIC_INI = pathlib.Path(__file__).resolve().parent.parent / "packages/memory/alembic.ini"
DEFAULT_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://bluebower:dev@localhost:5432/bluebower"
)
"""默认取 .env 里的 DATABASE_URL —— 否则会静默连到本地那个不存在的库。"""

NOW = datetime.now(UTC)
SEEDED_AT = NOW - timedelta(hours=2)  # ← 越过 10 分钟 debounce
RUBRIC_HASH = "sha256:poc0002"  # ← rubric 转英文，内容变了，hash 必须跟着变

# ══════════════════════════════════════════════════════════ 偏好
PREFERENCE = {
    "budget_max": 1_250_000,
    "budget_min": 600_000,
    "min_beds": 3,
    "min_baths": 1.0,
    "property_types": ["house", "townhouse"],
    "target_suburbs": ["Reservoir", "Preston", "Coburg", "Thornbury", "Pascoe Vale"],
    "min_land_size_sqm": None,
    "blacklist_keywords": [],
    "weights": {"commute": 0.3, "land": 0.25, "condition": 0.25, "school": 0.2},
    # 进 prompt 的数据 —— 按 CLAUDE.md 的语言规则必须是英文
    "negative_constraints": [
        "fronts a main road",
        "within 200m of high-voltage power lines",
        "no car space",
    ],
    "notify_fit_threshold": 75,
    "notify_value_threshold": 70,
    "notify_score_delta": 10,
    "notify_cooldown_days": 7,
    "price_drop_pct": 0.05,
    "price_drop_abs_aud": 25_000,
}

# rubric 的 prompt 与 anchors 都会被插进 Valuation 的 system 前缀 —— 是 prompt 文本，故英文
RUBRIC_PROMPT = """Score absolutely against the anchors below, never relative to
the other listings in this batch.
fit_score measures how well the property matches the buyer's preferences and is
independent of price; value_score measures how good the price is against market
evidence. The two are orthogonal and must not be merged."""

RUBRIC_ANCHORS = {
    "90": "Meets every hard requirement, commute <30min, no negative constraint hit, good condition",
    "75": "Meets the hard requirements with one clear shortcoming (single bathroom, needs renovation, long commute)",
    "60": "Meets the hard requirements but with two or more drawbacks, or one unresolved red flag",
    "40": "Barely meets the hard requirements, hits one negative constraint",
    "20": "Several negative constraints hit, or the evidence is seriously insufficient",
}

# ══════════════════════════════════════════════════════════ 市场基线（构造，非官方 VPSR）
# 五个季度 —— market_context 取最近 5 行算四季度趋势，少于 5 行趋势会失真。
QUARTERS = ["2025Q2", "2025Q3", "2025Q4", "2026Q1", "2026Q2"]
BASELINES: dict[str, list[int]] = {
    "Reservoir": [845_000, 852_000, 861_000, 872_000, 880_000],
    "Preston": [1_010_000, 1_022_000, 1_031_000, 1_044_000, 1_050_000],
    "Coburg": [1_195_000, 1_188_000, 1_183_000, 1_179_000, 1_180_000],
    "Thornbury": [1_290_000, 1_305_000, 1_318_000, 1_331_000, 1_340_000],
    "Pascoe Vale": [920_000, 928_000, 937_000, 944_000, 950_000],
}

# ══════════════════════════════════════════════════════════ 房源
# 每条对应一种 divergence 情形 —— 让 Triage 的分诊决策有真实分歧可判。
#
# 下面按列对齐读起来才像张表，ruff 会把它拆成一行一个键（每条 11 行），故关掉格式化。
# fmt: off
LISTINGS: list[dict] = [
    {
        "id": "poc-0001", "address": "14 Spring St", "suburb": "Reservoir",
        "beds": 3, "baths": 1.0, "cars": 2, "type": "house", "land": 557,
        "price": 690_000, "dom": 34,
        "desc": "Deceased estate, sold as is. Original kitchen and bathroom throughout. "
                "Solid brick veneer on a generous 557sqm allotment, walking distance to "
                "Reservoir Station. Executors require settlement flexibility.",
        "agency": "Ray White Reservoir",
    },
    {
        "id": "poc-0002", "address": "8 Gilbert Rd", "suburb": "Preston",
        "beds": 4, "baths": 2.0, "cars": 2, "type": "house", "land": 480,
        "price": 845_000, "dom": 12,
        "desc": "Mortgagee in possession. Four bedroom family home, renovated 2018, "
                "1.2km to Preston Market. All offers to be submitted in writing. "
                "Sold on an as-is basis with no vendor warranties.",
        "agency": "Nelson Alexander",
    },
    {
        "id": "poc-0003", "address": "51 Nicholson St", "suburb": "Coburg",
        "beds": 3, "baths": 1.0, "cars": 1, "type": "house", "land": 604,
        "price": 935_000, "dom": 48,
        "desc": "Renovator's delight! Bring your builder and your imagination. "
                "Period features throughout, 604sqm with rear lane access. "
                "Development potential STCA.",
        "agency": "Jellis Craig",
    },
    {
        "id": "poc-0004", "address": "6 Wales St", "suburb": "Thornbury",
        "beds": 4, "baths": 2.0, "cars": 2, "type": "house", "land": 478,
        "price": 1_185_000, "dom": 41,
        "desc": "Priced to sell — vendor has purchased elsewhere. Four bedrooms, "
                "two bathrooms, north facing rear yard. Recently reduced from $1,290,000. "
                "Walk to High Street trams and Thornbury Primary.",
        "agency": "Woodards",
    },
    {
        "id": "poc-0005", "address": "133 Cumberland Rd", "suburb": "Pascoe Vale",
        "beds": 3, "baths": 1.0, "cars": 1, "type": "house", "land": 812,
        "price": 1_150_000, "dom": 26,
        "desc": "Rare 812sqm landholding with development potential (STCA). "
                "Existing three bedroom weatherboard is liveable while you plan. "
                "Buyers should make their own enquiries regarding zoning and overlays.",
        "agency": "Barry Plant",
    },
    {
        "id": "poc-0006", "address": "27 Cheddar Rd", "suburb": "Reservoir",
        "beds": 3, "baths": 2.0, "cars": 1, "type": "townhouse", "land": 210,
        "price": 780_000, "dom": 8,
        "desc": "Near new townhouse, three bedrooms plus study, two bathrooms. "
                "Directly fronting Cheddar Road with tram at the door. "
                "Low maintenance courtyard, single garage.",
        "agency": "Love & Co",
    },
]
# fmt: on


async def seed(conn: asyncpg.Connection) -> None:
    # ── 偏好（changed_at 回拨 2h，见模块 docstring 的 debounce 警告）
    await conn.execute(
        "INSERT INTO user_preference (changed_at, payload) VALUES ($1, $2)",
        SEEDED_AT,
        PREFERENCE,  # dict —— JSON codec 负责序列化（db.py）
    )
    log.info("seeded user_preference (changed_at=%s)", SEEDED_AT.isoformat())

    # ── rubric
    await conn.execute(
        """INSERT INTO valuation_rubric (version_hash, changed_at, prompt, anchors)
           VALUES ($1, $2, $3, $4) ON CONFLICT (version_hash) DO NOTHING""",
        RUBRIC_HASH,
        SEEDED_AT,
        RUBRIC_PROMPT,
        RUBRIC_ANCHORS,
    )
    log.info("seeded valuation_rubric %s", RUBRIC_HASH)

    # ── 市场基线：5 个季度 × 5 个 suburb，house 与 townhouse 各一份
    rows = 0
    for suburb, prices in BASELINES.items():
        for offset, (quarter, price) in enumerate(zip(QUARTERS, prices, strict=True)):
            published = SEEDED_AT - timedelta(days=90 * (len(QUARTERS) - 1 - offset))
            for ptype, factor in (("house", 1.0), ("townhouse", 0.82)):
                await conn.execute(
                    """INSERT INTO market_baseline
                         (suburb, property_type, quarter, median_price, sale_count, published_at)
                       VALUES ($1,$2,$3,$4,$5,$6)
                       ON CONFLICT (suburb, property_type, quarter) DO NOTHING""",
                    suburb,
                    ptype,
                    quarter,
                    int(price * factor),
                    40 + offset * 3,
                    published,
                )
                rows += 1
    log.info("seeded market_baseline: %d rows", rows)

    # ── 房源 + 快照
    for item in LISTINGS:
        first_seen = NOW - timedelta(days=item["dom"])
        await conn.execute(
            """INSERT INTO listing
                 (id, source, source_id, address, suburb, postcode, beds, baths, carspaces,
                  property_type, land_size_sqm, latitude, longitude, status,
                  first_seen_at, last_seen_at)
               VALUES ($1,'seed',$1,$2,$3,NULL,$4,$5,$6,$7,$8,NULL,NULL,
                       'still_listed',$9,$10)
               ON CONFLICT (id) DO NOTHING""",
            item["id"],
            item["address"],
            item["suburb"],
            item["beds"],
            item["baths"],
            item["cars"],
            item["type"],
            item["land"],
            first_seen,
            NOW,
        )
        await conn.execute(
            """INSERT INTO listing_snapshot
                 (listing_id, snapshot_at, asking_price, price_guide_text, status,
                  description, agency, auction_date, next_inspection_at, change_kind)
               VALUES ($1,$2,$3,NULL,'still_listed',$4,$5,$6,NULL,'NEW')""",
            item["id"],
            first_seen,
            item["price"],
            item["desc"],
            item["agency"],
            date.today() + timedelta(days=14),
        )
    log.info("seeded %d listings (+ snapshots)", len(LISTINGS))


def migrate(database_url: str, *, drop: bool) -> None:
    """跑 alembic —— **必须在 asyncio.run 之外**。

    `migrations/env.py` 内部自己调 `asyncio.run()`（异步引擎），从已在运行的事件
    循环里再调一次会 RuntimeError。所以建表是同步阶段，种子才进异步阶段。
    """
    cfg = Config(str(ALEMBIC_INI))
    os.environ["DATABASE_URL"] = database_url  # env.py 从这里读
    if drop:
        command.downgrade(cfg, "base")
        log.warning("downgraded to base (all tables dropped)")
    command.upgrade(cfg, "head")


async def main_async(database_url: str) -> None:
    pool = await create_pool(database_url)
    # 本地无 Service Bus —— 走 queue.py 的 Postgres 实现（自带建表）
    await PostgresQueue(pool).setup()
    log.info("queue table ready")

    async with pool.acquire() as conn:
        already = await conn.fetchval("SELECT count(*) FROM user_preference")
        if already:
            log.info("already seeded (user_preference has %d rows) — skipping seed", already)
        else:
            await seed(conn)
    await pool.close()

    log.info("bootstrap done. 下一步：设置 ANTHROPIC_API_KEY 后 uv run bluebower-worker --once")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=DEFAULT_URL)
    parser.add_argument("--drop", action="store_true", help="先 downgrade base 清空再建")
    args = parser.parse_args()

    migrate(args.database_url, drop=args.drop)  # 同步阶段
    asyncio.run(main_async(args.database_url))  # 异步阶段


if __name__ == "__main__":
    main()
