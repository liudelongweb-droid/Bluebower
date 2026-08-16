"""房源看板。design.md §9。

`response_model` 直接吃 packages/contracts 的模型 —— 于是
openapi-typescript 生成的前端类型与 agent 契约同源（一处定义，三处复用）。
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from ..deps import PoolDep

router = APIRouter(prefix="/listings", tags=["listings"])

_MONEY_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*([km])?", re.IGNORECASE)


def _price_band(text: str | None) -> tuple[int | None, int | None]:
    """从 `price_guide_text` 原文里取出指示价**区间**的上下界。

    `asking_price` 是 collector 压出来的中值（`parse_rea_saved.py::_parse_price`
    ——「下界是广告噱头、上界过于悲观，中值是唯一无偏的选择」）。中值适合排序和
    硬过滤，但**看板上把区间画成一个点是在假装精度**：EOI 房源的
    "Indicative price: $2,100,000 - $2,300,000" 是 20 万宽的一段，不是 $2.2M。

    所以这里只在**展示层**把区间还原出来，`asking_price` 保持中值不动 ——
    两个字段回答两个不同的问题。

    只有解析出 ≥2 个金额才算区间：明码标价的 "$1,500,000" 返回 `(None, None)`，
    让前端画一个点而不是一条零宽的带。正则要求 `$` 前缀，所以文案里的
    "Close Tue 18 Aug 3.00pm" 不会被误当成金额。

    ⚠️ 与 collector 的正则**重复了一份**。scripts/ 不是可安装的包，抬到
    packages/contracts 又会让契约包长出解析逻辑；两处都只依赖 REA 的金额写法，
    真要变也是一起变。
    """
    if not text:
        return None, None
    values: list[int] = []
    for amount, unit in _MONEY_RE.findall(text):
        try:
            number = float(amount.replace(",", ""))
        except ValueError:
            continue
        if unit and unit.lower() == "m":
            number *= 1_000_000
        elif unit and unit.lower() == "k":
            number *= 1_000
        values.append(int(number))
    if len(values) < 2:
        return None, None
    return min(values), max(values)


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
    """区间房源为**中值** —— 排序与硬过滤用它。展示区间请用下面两个字段。"""
    price_guide_text: str | None
    price_low: int | None
    price_high: int | None
    """指示价区间。明码标价或无价房源为 None，此时看板只画 `asking_price` 一个点。"""
    image_templates: list[str]
    """照片 URL 模板，含 `{size}` 占位符 —— 尺寸由前端按用途替换。

    ⚠️ 这些 URL 交给浏览器的 `<img src>`，服务端从不去取。"""
    floorplan_templates: list[str]
    """户型图 URL 模板。与照片分开，因为它们回答的是不同的问题 ——
    照片是氛围，户型图是房间怎么连。混在一条图片流里前者会淹掉后者。

    常见为空列表（中介没上传），那是正常状态。"""

    fit_score: float
    value_score: float
    fit_rationale: str
    value_rationale: str
    red_flags: list[str]
    confidence: str
    """模型对**自己这次判断**的置信度。与 `covered_weight` 是两回事：
    覆盖率说「有多少条准则判出来了」，它说「判出来的那些有多站得住」。"""
    research_degraded: bool
    """这次评分所依据的那份调研是否被降级（墙钟超时 / 工具调用上限）。

    **与 `confidence == "low"` 不是一回事，也不能互相推导。** 前者是「数据不全，
    用部分结果评的分」，后者是模型对证据强度的自我评估。`persist.py` 里两者
    任一成立都会把候选标成 `SCORED_DEGRADED` —— 但对读的人来说，
    「调研没跑完」和「跑完了但证据不足」该做的事完全不同。
    """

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
                   l.property_type, s.asking_price, s.price_guide_text,
                   s.image_templates,
                   s.floorplan_templates,
                   v.fit_score, v.value_score, v.fit_rationale, v.value_rationale,
                   v.red_flags, v.confidence, v.scored_at,
                   v.preference_version, v.rubric_version,
                   v.divergence->>'asking_vs_median_pct' AS asking_vs_median_pct,
                   COALESCE(rr.degraded, FALSE) AS research_degraded,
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
            -- 绑到**这次评分用的那个快照**，不是最新的调研：房源改价后会有新快照，
            -- 而当前这个分数依据的仍是旧快照上的那份调研。取最新会张冠李戴。
            LEFT JOIN LATERAL (
                SELECT degraded FROM research_report
                WHERE listing_id = l.id AND listing_snapshot_id = v.listing_snapshot_id
                ORDER BY created_at DESC LIMIT 1
            ) rr ON TRUE
            WHERE l.status = 'still_listed'
              AND v.fit_score >= $1 AND v.value_score >= $2
            ORDER BY {order}
            LIMIT $3
            """,
            min_fit,
            min_value,
            limit,
        )

    cards: list[ListingCard] = []
    for r in rows:
        low, high = _price_band(r["price_guide_text"])
        cards.append(
            ListingCard(
                listing_id=r["listing_id"],
                address=r["address"],
                suburb=r["suburb"],
                beds=r["beds"],
                baths=r["baths"],
                property_type=r["property_type"],
                asking_price=r["asking_price"],
                price_guide_text=r["price_guide_text"],
                price_low=low,
                price_high=high,
                # `create_pool` 在每条连接上注册了 json/jsonb codec，所以这里
                # 拿到的已经是 list —— 与旁边的 red_flags 同样处理，别再 json.loads
                image_templates=list(r["image_templates"] or []),
                floorplan_templates=list(r["floorplan_templates"] or []),
                fit_score=r["fit_score"],
                value_score=r["value_score"],
                fit_rationale=r["fit_rationale"],
                value_rationale=r["value_rationale"],
                red_flags=list(r["red_flags"] or []),
                confidence=r["confidence"],
                research_degraded=r["research_degraded"],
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
        )
    return cards
