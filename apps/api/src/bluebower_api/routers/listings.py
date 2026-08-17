"""房源看板。design.md §9。

`response_model` 直接吃 packages/contracts 的模型 —— 于是
openapi-typescript 生成的前端类型与 agent 契约同源（一处定义，三处复用）。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from bluebower_contracts import (
    FIT_MAX,
    FIT_MIN,
    LabelState,
    ListingLabel,
    ValueState,
    Verdict,
    value_state,
)
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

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
    status: str
    """still_listed / under_offer / sold / withdrawn。

    **value_score 的解释完全取决于它。** 房子还在市场上时那个分数是一个
    **推测**（「我认为这个价定得偏低」），没有任何东西验证过；成交之后才有
    地面真相。卡片必须把这两种状态分开显示，否则一个 78 分看起来永远像结论。
    """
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

    # ── 人工标签（§7 的地面真相）。跟着卡片一起查，避免展开时的 N+1。
    label_fit: int | None
    """1–10 主观评分。`None` = 这一轴还没标。"""
    label_sold_price: int | None
    """真实成交价。value 轴的地面真相 —— 不是一个评分。"""
    label_note: str | None
    label_state: LabelState
    """**由服务端算**：它依赖「当前偏好版本」，而那是服务端才有的事实。
    在前端镜像一份判定规则，等于让「标签算不算过期」有两个答案。"""
    value_state: ValueState
    """`value_score` 被验证了没有。与 `label_state` **正交** —— 一个讲你标没标，
    一个讲市场裁决了没有，两者的进度互不相干。规则在契约层（`value_state()`），
    不在 React 组件里：那是一条领域事实，不是界面细节。"""

    # ── 最近一次反馈（§5.5）。与上面的标签是**两条不同的回路**：
    # 标签是 eval 的地面真相，永远不回流进分数；反馈是偏好信号，将来会经
    # §5.6 的检索影响下一轮评分。混成一个字段会让「这个分数被什么影响过」
    # 这个问题答不上来。
    # ⚠️ 三个字段都**不给默认值**。给了默认值，OpenAPI 里它们就是 optional，
    # 于是生成的 TS 类型是 `feedback_verdict?: ... | null` —— 而这个接口永远会
    # 带上它们（没有反馈时是 null）。`?` 会让前端多写一路 undefined 分支去处理
    # 一个不会发生的情况，而那一路永远不会被执行、也就永远不会被发现写错了。
    feedback_verdict: Literal["liked", "skipped"] | None
    """`feedback` 表是**追加式**的 —— 同一套房可以先 skipped 后 liked。
    卡片显示最近那一条：它是「你现在怎么看」，历史留在表里给检索用。"""
    feedback_reason: str | None
    """那句话本身就是 §5.6 方案 C 的 embedding 输入，所以它比 verdict 值钱 ——
    「太靠主干道」能匹配到下一套临街的房子，一个 skipped 不能。"""
    feedback_at: str | None


class AssessmentRow(BaseModel):
    """单条准则的判定 —— **fit_score 的可追溯性全在这里**。

    看板只显示 84.7 是不够的：那个数字是加权和，而用户要问的是「哪条准则拉高了、
    哪条拖后腿、哪条根本没判出来」。`evidence` 是模型与代码写下的具体依据
    （"falls within Balwyn High School (2026 boundary)"），不是分类标签。
    """

    criterion_key: str
    verdict: Verdict
    """契约层的枚举，不是 `str`。
    这一列在库里有 CHECK 约束，取值本来就只有三个 —— 声明成 `str` 只是让
    OpenAPI（以及由它生成的前端类型）比事实宽，白丢一层判别。"""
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
    include_closed: Annotated[bool, Query()] = False,
) -> list[ListingCard]:
    """默认只看在售的 —— 已成交的房源不可行动，放进主列表只会稀释它。

    但 `include_closed` 必须存在：成交价是 value 轴唯一的地面真相
    （§5.1.3「sold 不删 —— 它是 eval 的标签源」），而录入它的入口在卡片上。
    没有这个开关，那个输入框对真正卖掉的房子永远够不着。
    """
    order = {
        "fit": "v.fit_score DESC",
        "value": "v.value_score DESC",
        "newest": "l.first_seen_at DESC",
    }[sort]

    async with pool.acquire() as conn:
        # 「标签过不过期」要和**当前**版本比，所以先把当前版本取出来。
        # 一次查询、循环外，而不是每张卡片各查一次。
        current_pref, current_criteria = await _current_versions(conn)
        rows = await conn.fetch(
            f"""
            SELECT l.id AS listing_id, l.address, l.suburb, l.beds, l.baths,
                   l.property_type, l.status, s.asking_price, s.price_guide_text,
                   s.image_templates,
                   s.floorplan_templates,
                   v.fit_score, v.value_score, v.fit_rationale, v.value_rationale,
                   v.red_flags, v.confidence, v.scored_at,
                   v.preference_version, v.rubric_version,
                   v.divergence->>'asking_vs_median_pct' AS asking_vs_median_pct,
                   COALESCE(rr.degraded, FALSE) AS research_degraded,
                   b.median_price AS vic_median_price,
                   EXTRACT(DAY FROM now() - l.first_seen_at)::int AS days_on_market,
                   lab.fit AS label_fit, lab.sold_price AS label_sold_price,
                   lab.note AS label_note,
                   lab.preference_version AS label_pref_version,
                   lab.criterion_set_version AS label_criteria_version,
                   fb.verdict AS feedback_verdict, fb.reason AS feedback_reason,
                   fb.created_at AS feedback_at
            FROM listing l
            JOIN listing_valuation v ON v.listing_id = l.id
            JOIN listing_snapshot s ON s.id = v.listing_snapshot_id
            -- LEFT JOIN：没标过的房源照样要出现在看板上，只是状态是 unlabelled
            LEFT JOIN listing_label lab ON lab.listing_id = l.id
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
            -- feedback 是追加式的日志，一套房可以有很多条。卡片只要最近那一条，
            -- 历史留在表里 —— §5.6 的检索要的是全部理由，不是最新状态。
            LEFT JOIN LATERAL (
                SELECT verdict, reason, created_at FROM feedback
                WHERE listing_id = l.id
                ORDER BY created_at DESC LIMIT 1
            ) fb ON TRUE
            WHERE ($4 OR l.status = 'still_listed')
              AND v.fit_score >= $1 AND v.value_score >= $2
            ORDER BY {order}
            LIMIT $3
            """,
            min_fit,
            min_value,
            limit,
            include_closed,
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
                status=r["status"],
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
                label_fit=r["label_fit"],
                label_sold_price=r["label_sold_price"],
                label_note=r["label_note"],
                label_state=_label_state(
                    r["label_fit"],
                    r["label_pref_version"],
                    r["label_criteria_version"],
                    current_pref,
                    current_criteria,
                ),
                value_state=value_state(r["status"], r["label_sold_price"]),
                feedback_verdict=r["feedback_verdict"],
                feedback_reason=r["feedback_reason"],
                feedback_at=(
                    r["feedback_at"].isoformat() if r["feedback_at"] is not None else None
                ),
            )
        )
    return cards


async def _current_versions(conn: Any) -> tuple[int | None, int | None]:
    """当前偏好版本与准则集版本。两者都可能不存在（全新库）。"""
    pref = await conn.fetchval("SELECT max(version) FROM user_preference")
    criteria = await conn.fetchval("SELECT max(version) FROM criterion_set")
    return pref, criteria


def _label_state(
    fit: int | None,
    label_pref: int | None,
    label_criteria: int | None,
    current_pref: int | None,
    current_criteria: int | None,
) -> LabelState:
    """卡片上那个状态。**服务端算** —— 见 `ListingCard.label_state`。

    与 `ListingLabel.state()` 逻辑相同，但这里走的是裸 SQL 的行而不是契约实例
    （整个仓库的查询都是裸 asyncpg），所以是一个独立的小函数而不是构造一个
    `ListingLabel` 再问它。判定规则只有一条，写两遍不值得。
    """
    if fit is None:
        return LabelState.UNLABELLED
    if label_pref != current_pref or label_criteria != current_criteria:
        return LabelState.STALE
    return LabelState.CURRENT


class LabelUpdate(BaseModel):
    """卡片上提交的标签。两个字段都可为空 —— 只填 fit、或房子卖了之后只补
    `sold_price`，都是正常路径。"""

    fit: int | None = Field(default=None, ge=FIT_MIN, le=FIT_MAX)
    sold_price: int | None = Field(default=None, gt=0)
    note: str | None = None


@router.put("/{listing_id}/label", response_model=ListingLabel)
async def put_label(listing_id: str, body: LabelUpdate, pool: PoolDep) -> ListingLabel:
    """记下（或改写）一套房源的人工标签。

    ⚠️ **写入时把当前的偏好/准则版本一起钉住。** 那两个数字是这条标签的有效期：
    fit 评的是「多符合**当时的**我」，而偏好会变。不记版本，一次预算调整就会让
    所有旧标签静默地继续参与指标，且看起来完全正常。

    覆盖式更新（`ON CONFLICT DO UPDATE`），不留历史 —— 理由见迁移
    `0008_listing_label` 的 docstring。

    ⚠️ **三个字段全空 = 删掉这一行，而不是留一个空壳。** 一条 fit / 成交价 / 备注
    都没有的标签不是标签，它只是行噪音：`listing_label` 的行数会与「标过几条」
    对不上，而那个数字是判断 golden set 大小的第一眼依据。
    """
    now = datetime.now(UTC)
    if body.fit is None and body.sold_price is None and not (body.note or "").strip():
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM listing_label WHERE listing_id = $1", listing_id)
        # 形状保持一致 —— 前端看到 fit=None 就渲染成 unlabelled，与从未标过无异
        return ListingLabel(listing_id=listing_id, labelled_at=now)

    async with pool.acquire() as conn:
        current_pref, current_criteria = await _current_versions(conn)
        row = await conn.fetchrow(
            """
            INSERT INTO listing_label
                (listing_id, fit, sold_price, note, labelled_at,
                 preference_version, criterion_set_version)
            VALUES ($1,$2,$3,$4,$5,$6,$7)
            ON CONFLICT (listing_id) DO UPDATE SET
                fit = EXCLUDED.fit,
                sold_price = EXCLUDED.sold_price,
                note = EXCLUDED.note,
                labelled_at = EXCLUDED.labelled_at,
                preference_version = EXCLUDED.preference_version,
                criterion_set_version = EXCLUDED.criterion_set_version
            RETURNING listing_id, fit, sold_price, note, labelled_at,
                      preference_version, criterion_set_version
            """,
            listing_id,
            body.fit,
            body.sold_price,
            body.note,
            now,
            current_pref,
            current_criteria,
        )
    if row is None:  # pragma: no cover
        raise HTTPException(500, "upsert returned no row")
    return ListingLabel(**dict(row))
