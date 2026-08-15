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


class AssessmentRow(BaseModel):
    """单条准则的判定 —— **fit_score 的可追溯性全在这里**。

    看板只显示 84.7 是不够的：那个数字是加权和，而用户要问的是「哪条准则拉高了、
    哪条拖后腿、哪条根本没判出来」。`evidence` 是模型与代码写下的具体依据
    （"falls within Balwyn High School (2026 boundary)"），不是分类标签。
    """

    criterion_key: str
    verdict: str
    score: float | None
    """`unknown` 时为 None —— 数据库的 CHECK 约束保证这两者一致。"""
    evidence: str
    weight: float
    label: str


@router.get("/{listing_id}/assessments", response_model=list[AssessmentRow])
async def assessments(listing_id: str, pool: PoolDep) -> list[AssessmentRow]:
    """某房源在**当前准则集版本**下的全部判定。

    join 准则集是为了拿 `weight` 与 `label` —— 判定表只存 key，权重属于准则定义。
    按权重降序：读的人先看到影响最大的那条。
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            WITH current AS (
                SELECT version, payload FROM criterion_set ORDER BY version DESC LIMIT 1
            ), defs AS (
                SELECT c->>'key' AS key,
                       (c->>'weight')::float8 AS weight,
                       c->>'label' AS label
                FROM current, jsonb_array_elements(current.payload) AS c
            )
            SELECT a.criterion_key, a.verdict, a.score, a.evidence,
                   COALESCE(d.weight, 0) AS weight,
                   COALESCE(d.label, a.criterion_key) AS label
            FROM criterion_assessment a
            JOIN current ON current.version = a.criterion_set_version
            LEFT JOIN defs d ON d.key = a.criterion_key
            WHERE a.listing_id = $1
            ORDER BY COALESCE(d.weight, 0) DESC, a.criterion_key
            """,
            listing_id,
        )
    return [
        AssessmentRow(
            criterion_key=r["criterion_key"],
            verdict=r["verdict"],
            score=r["score"],
            evidence=r["evidence"],
            weight=r["weight"],
            label=r["label"],
        )
        for r in rows
    ]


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
            """,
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
