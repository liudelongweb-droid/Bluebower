"""房源看板。design.md §9。

`response_model` 直接吃 packages/contracts 的模型 —— 于是
openapi-typescript 生成的前端类型与 agent 契约同源（一处定义，三处复用）。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from ..deps import PoolDep

router = APIRouter(prefix="/listings", tags=["listings"])


class ListingCard(BaseModel):
    """看板一行。刻意不是 NormalizedListing —— 它是**读模型**，
    把领域表与评分表 join 后的投影，含前端要展示的三源价格对比。"""

    listing_id: str
    address: str
    suburb: str
    beds: int
    baths: float
    property_type: str
    asking_price: int | None

    fit_score: float
    value_score: float
    fit_rationale: str
    value_rationale: str
    red_flags: list[str]
    confidence: str

    # 三源价格对比图的数据（§9 房源看板）
    vic_median_price: int | None
    domain_avm_estimate: int | None
    asking_vs_median_pct: float | None

    scored_at: str
    preference_version: int
    rubric_version: str
    """归因字段 —— 看板显示「此分数按你上一版预算计算」。"""
    days_on_market: int


@router.get("", response_model=list[ListingCard])
async def list_listings(
    pool: PoolDep,
    sort: Annotated[Literal["fit", "value", "newest"], Query()] = "fit",
    min_fit: Annotated[float, Query(ge=0, le=100)] = 0,
    min_value: Annotated[float, Query(ge=0, le=100)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ListingCard]:
    order = {
        "fit": "v.fit_score DESC",
        "value": "v.value_score DESC",
        "newest": "l.first_seen_at DESC",
    }[sort]

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT l.id AS listing_id, l.address, l.suburb, l.beds, l.baths,
                   l.property_type, s.asking_price,
                   v.fit_score, v.value_score, v.fit_rationale, v.value_rationale,
                   v.red_flags, v.confidence, v.scored_at,
                   v.preference_version, v.rubric_version,
                   v.divergence->>'asking_vs_median_pct' AS asking_vs_median_pct,
                   b.median_price AS vic_median_price,
                   EXTRACT(DAY FROM now() - l.first_seen_at)::int AS days_on_market
            FROM listing l
            JOIN listing_valuation v ON v.listing_id = l.id
            JOIN listing_snapshot s ON s.id = v.listing_snapshot_id
            LEFT JOIN LATERAL (
                SELECT median_price FROM market_baseline
                WHERE suburb = l.suburb AND property_type = l.property_type
                ORDER BY published_at DESC LIMIT 1
            ) b ON TRUE
            WHERE l.status = 'still_listed'
              AND v.fit_score >= $1 AND v.value_score >= $2
            ORDER BY {order}
            LIMIT $3
            """,  # noqa: S608 - order 来自受限字面量映射，非用户输入
            min_fit,
            min_value,
            limit,
        )

    return [
        ListingCard(
            listing_id=r["listing_id"],
            address=r["address"],
            suburb=r["suburb"],
            beds=r["beds"],
            baths=r["baths"],
            property_type=r["property_type"],
            asking_price=r["asking_price"],
            fit_score=r["fit_score"],
            value_score=r["value_score"],
            fit_rationale=r["fit_rationale"],
            value_rationale=r["value_rationale"],
            red_flags=list(r["red_flags"] or []),
            confidence=r["confidence"],
            vic_median_price=r["vic_median_price"],
            domain_avm_estimate=None,
            asking_vs_median_pct=(
                float(r["asking_vs_median_pct"]) if r["asking_vs_median_pct"] else None
            ),
            scored_at=r["scored_at"].isoformat(),
            preference_version=r["preference_version"],
            rubric_version=r["rubric_version"],
            days_on_market=r["days_on_market"] or 0,
        )
        for r in rows
    ]
