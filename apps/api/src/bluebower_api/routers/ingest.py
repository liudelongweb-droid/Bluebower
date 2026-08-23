"""浏览器扩展的落点。design.md §9。

扩展抓到的东西此前写成磁盘文件（`scripts/ingest_dev_server.py`），那是为了先证明
数据通路。这里是它的正式落点：**带认证**，写进库，收藏还会触发主流程。

## 三层，各自回答一个问题

    browse_event      时间戳 + id，每次浏览一行      「看过几次、什么时候」
    listing_snapshot  完整内容，变了才追加            「那时候它长什么样」
    favorite          一人一房一行                    「哪些在我的清单里」

**解析不在这里。** `bluebower_collector.rea_payload` 是唯一一份，另存脚本与本端点
共用 —— 那份逻辑里每条分支都是实测出来的，复制一份必然漂移。

## 为什么只有收藏入队

浏览是被动的：随便点开一套房不代表想让它花钱跑一遍 triage + research + valuation。
收藏是明确意图，所以它入队。至于**已入库房源的内容变化**，不需要在这里入队 ——
新快照一落地，§5.1.4 的失效查询就会把它判成 `listing_changed` 并送进增量 lane。
在这里再入一次队等于同一件事有两个触发源，而其中一个是声明式、幂等的，另一个不是。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from bluebower_collector import ParsedPage, PayloadError, parse_page, parse_payload
from bluebower_contracts import FavoriteStatus, FavoriteTrigger
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..auth import CurrentUser
from ..deps import PoolDep, QueueDep, as_user

router = APIRouter(prefix="/ingest", tags=["ingest"])


class Capture(BaseModel):
    """扩展发来的一条抓取消息。

    字段名带 camelCase **别名**：消息由 content.js 组装，那边的惯例是 camelCase，
    而 Python 这侧不该因此变成 camelCase。别名让两边各自保持自己的写法。
    """

    model_config = ConfigDict(populate_by_name=True)

    url: str
    listing_id: str | None = Field(default=None, alias="listingId")
    """URL 尾部的房源 id。用来确认这份 payload 确实属于这条 URL。"""
    captured_at: datetime | None = Field(default=None, alias="capturedAt")

    script: str = ""
    """整页加载时：服务端渲染文档里那个内联 `<script>` 的原文。"""
    payload: dict[str, Any] | None = None
    """站内跳转时：扩展从页面自己的请求里拦到的响应，已经剥掉 `{"data": ...}` 外层。

    两者二选一。**同一条房源从两条路进来会得到同一个解析结果**，因为剥完包装之后
    形状相同，`bluebower_collector` 里也只有一份读法。"""


class FavoriteCapture(Capture):
    state: Literal["saved", "unsaved"]
    """REA 那颗星现在是什么状态。这是**页面上的**状态，不是我们库里的。"""
    trigger: FavoriteTrigger = FavoriteTrigger.ON_LOAD


class ViewReceipt(BaseModel):
    listing_id: str
    views: int
    """这个人看过这套房子的累计次数，含本次。"""
    snapshot_written: bool
    """False = 内容与上一份快照相同，或这份 payload 比已有的薄，没有追加。"""
    has_description: bool
    """这份 payload 里有没有中介文案。

    整页加载一定有；站内跳转拦到的那份**未必**有 —— 客户端那次查询要哪些字段由
    REA 决定。这个字段就是为了让答案在第一次真实站内跳转时直接出现在日志里，
    而不是靠推测。文案是 Triage 与 semantic 准则唯一的文本来源，缺了会静默地
    压低分数。"""


class FavoriteReceipt(BaseModel):
    listing_id: str
    state: Literal["saved", "unsaved"]
    changed: bool
    """False = 早就收藏过了（或本来就没收藏）。重复消息是常态，不是错误。"""
    run_id: str | None = None
    """新收藏才会入队并返回 run_id。"""


def _parse(body: Capture) -> ParsedPage:
    """消息里的数据 → 解析结果，并确认它属于这条 URL 的房源。"""
    try:
        page = (
            parse_payload(body.payload)
            if body.payload is not None
            # 列表页收藏时送来的是整篇结果页文档，靠 id 从里面挑出那一条。
            else parse_page(body.script, listing_id=body.listing_id)
        )
    except PayloadError as exc:
        # 三种 reason 指向完全不同的原因（不是房源页 / 页面结构变了 / 数据不完整），
        # 原样带出去 —— 合成一句「解析失败」会让排查从看日志变成自己下载页面剥。
        raise HTTPException(422, f"cannot parse listing payload: {exc.reason}") from exc

    if body.listing_id and page.source_id != body.listing_id:
        raise HTTPException(409, f"URL says {body.listing_id}, payload says {page.source_id}")
    return page


# 与上一份快照比对的字段 —— **一次挂牌活动**里会变的东西。
#
# 刻意不含坐标、房型、地块面积：那些属于**房子**，不属于这次广告。这条分界不是
# 洁癖，是 `listing` 表将来要拆成 `property` / `listing` 两张的那条线（见
# `bluebower_memory.models.Listing` 的 ⚠️ 段）。在拆之前，写入侧先按它分组：
#
#   房产类   就地更新（`_upsert` 里的 COALESCE）—— 同一套房子的事实不该有两份
#   挂牌类   变了就追加快照 —— 价格历史不可篡改，降价检测靠比较它
#
# 这样那次拆表是搬移，不是考古。
_SNAPSHOT_FIELDS = (
    "asking_price",
    "price_guide_text",
    "status",
    "description",
    "image_templates",
    "floorplan_templates",
    "agency",
)


def _snapshot_values(page: ParsedPage) -> tuple[Any, ...]:
    """顺序必须与 `_SNAPSHOT_FIELDS` 一致 —— 比对和 INSERT 都依赖这个顺序。"""
    listing = page.listing
    return (
        listing.asking_price,
        listing.price_guide_text,
        listing.status.value,
        listing.description,
        listing.image_templates,
        listing.floorplan_templates,
        listing.agency,
    )


def _listing_id_from(body: FavoriteCapture) -> str:
    """URL 上的 id → 我们的房源 id。

    **不带 payload 的消息只有这一个线索。** 取消收藏一直是这样（它是一条状态变更，
    不是一份快照），收藏在「我的收藏」这类没有房源数据的页面上也是这样。
    """
    if not body.listing_id:
        raise HTTPException(422, "this message needs a listingId")
    return f"rea-{body.listing_id}"


async def _upsert(conn: Any, page: ParsedPage, now: datetime) -> tuple[str, bool]:
    """写 `listing`（有则更新）+ 必要时追加一份快照。返回 `(listing_id, 是否追加)`。

    id 形如 `rea-151605420`，与 `scripts/load_rea_listings.py` 一致 —— 同一条房源
    从另存路径和扩展路径进来必须落到同一行，否则会出现两套评分。
    """
    listing = page.listing
    listing_id = f"rea-{listing.source_id}"

    await conn.execute(
        """
        INSERT INTO listing
          (id, source, source_id, address, suburb, postcode, beds, baths, carspaces,
           property_type, land_size_sqm, latitude, longitude, status,
           sold_price, sold_at, first_seen_at, last_seen_at)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$17)
        ON CONFLICT (id) DO UPDATE SET
           last_seen_at  = EXCLUDED.last_seen_at,
           status        = EXCLUDED.status,
           latitude      = COALESCE(EXCLUDED.latitude, listing.latitude),
           longitude     = COALESCE(EXCLUDED.longitude, listing.longitude),
           land_size_sqm = COALESCE(EXCLUDED.land_size_sqm, listing.land_size_sqm),
           -- 成交事实同样「已有的不被 NULL 覆盖」：中介偶尔把已售页面撤回在售
           -- （重新挂牌），那时新 payload 没有成交价，但**上一次成交确实发生过**。
           sold_price    = COALESCE(EXCLUDED.sold_price, listing.sold_price),
           sold_at       = COALESCE(EXCLUDED.sold_at, listing.sold_at)
        """,
        # COALESCE 的方向是「已有的不被 NULL 覆盖」：坐标与地块面积可能是事后补上的
        # （另存路径用 Vicmap 地籍补过 land_size），一次缺值的抓取不该把它们抹掉。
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
        listing.latitude,
        listing.longitude,
        listing.status.value,
        listing.sold_price,
        listing.sold_at,
        now,
    )

    columns = ", ".join(_SNAPSHOT_FIELDS)
    prior = await conn.fetchrow(
        f"""SELECT {columns} FROM listing_snapshot
            WHERE listing_id = $1 ORDER BY snapshot_at DESC LIMIT 1""",
        listing_id,
    )
    values = _snapshot_values(page)
    if prior is not None and tuple(prior[name] for name in _SNAPSHOT_FIELDS) == values:
        # 内容一模一样 —— 不追加。append-only 是为了留住**变化**，不是留住重复；
        # 而且每追加一行都会让失效查询判它 `listing_changed`，白花一次重评的钱。
        return listing_id, False

    if prior is not None and listing.description is None and prior["description"] is not None:
        # ⚠️ **薄的 payload 不能覆盖厚的。**
        #
        # 站内跳转拦到的那份响应未必带 `PropertyDescriptionComponent` —— 客户端
        # 那次查询要什么由 REA 决定，而首屏文档一定带。若照写，快照会在"有文案"
        # 与"没文案"之间来回跳：每跳一次都是一条 `listing_changed`，触发一次重评，
        # 而 Triage 与 semantic 准则的唯一文本来源正是这段文案 —— 于是同一套房子
        # 的分数会随进入方式而变。
        #
        # 所以这一跳不记为变化。真正的内容变化会在下一次整页加载时被记下来。
        return listing_id, False

    # 只有价格变了才叫 PRICE_CHANGED。改文案、换图、加户型图同样让 divergence 与
    # triage 失效，但把它们记成「改价」会污染价格历史。
    if prior is None:
        change_kind = "NEW"
    elif prior["asking_price"] != listing.asking_price:
        change_kind = "PRICE_CHANGED"
    else:
        change_kind = "CONTENT_CHANGED"

    await conn.execute(
        """
        INSERT INTO listing_snapshot
          (listing_id, snapshot_at, asking_price, price_guide_text, status, description,
           image_templates, floorplan_templates, agency, auction_date,
           next_inspection_at, change_kind)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,NULL,NULL,$10)
        """,
        # 图片模板直接传 list —— `create_pool` 已在连接上注册了 jsonb encoder。
        # 再 json.dumps 一次会把数组存成一个 JSON **字符串**，读出来是 str 不是
        # list，而且不报错。
        listing_id,
        now,
        *values,
        change_kind,
    )
    return listing_id, True


@router.post("/view", response_model=ViewReceipt)
async def record_view(body: Capture, user: CurrentUser, pool: PoolDep) -> ViewReceipt:
    """看了一眼。每次都记一行浏览，内容变了才追加快照。"""
    page = _parse(body)
    now = datetime.now(UTC)
    async with as_user(pool, user.id) as conn, conn.transaction():
        listing_id, snapshot_written = await _upsert(conn, page, now)
        await conn.execute(
            "INSERT INTO browse_event (user_id, listing_id, seen_at, url) VALUES ($1,$2,$3,$4)",
            user.id,
            listing_id,
            now,
            body.url,
        )
        views = await conn.fetchval(
            "SELECT count(*) FROM browse_event WHERE user_id = $1 AND listing_id = $2",
            user.id,
            listing_id,
        )
    return ViewReceipt(
        listing_id=listing_id,
        views=int(views),
        snapshot_written=snapshot_written,
        has_description=page.listing.description is not None,
    )


@router.post("/favorite", response_model=FavoriteReceipt)
async def record_favorite(
    body: FavoriteCapture, user: CurrentUser, pool: PoolDep, queue: QueueDep
) -> FavoriteReceipt:
    """REA 那颗收藏星的状态变更。新收藏会入队跑主流程。"""
    if body.state == "unsaved":
        # 取消收藏**不带 payload** —— 它是一条状态变更，不是一份快照，所以这里
        # 不解析、不写 listing。房源 id 只能从 URL 上取。
        listing_id = _listing_id_from(body)
        async with as_user(pool, user.id) as conn:
            # **不删行，改状态。**"收了又取消"是最强的那一类负向信号 —— 看过、
            # 认真到愿意收藏、然后改了主意。DELETE 掉之后这套房子与从未被看上过
            # 的毫无区别。
            #
            # `AND status = 'active'` 让重复的取消消息成为空操作，于是第一次取消
            # 的时刻不会被后面几条覆盖。
            updated = await conn.execute(
                """UPDATE favorite SET status = $3, status_changed_at = $4
                    WHERE user_id = $1 AND listing_id = $2 AND status = $5""",
                user.id,
                listing_id,
                FavoriteStatus.REMOVED.value,
                datetime.now(UTC),
                FavoriteStatus.ACTIVE.value,
            )
            # **撤销掉还没投递的那一轮。** 收藏会入队，而队列有 20 秒的投递延迟
            # （`DELIVERY_DELAY`）——收错了马上取消，这一句让那次点击一分钱都不花。
            # 过了延迟窗口才取消就删不掉了：那时它已经被取走，跑到一半。
            #
            # 删的是这个人的这条房源的**所有**待投递行：同一条房源可能被入队多次
            # （每次收藏一个新 run_id），撤销要撤干净。
            await conn.execute(
                "DELETE FROM work_queue WHERE user_id = $1 AND listing_id = $2",
                user.id,
                listing_id,
            )
        # asyncpg 的 execute 返回命令标签（"UPDATE 1" / "UPDATE 0"）。
        return FavoriteReceipt(
            listing_id=listing_id, state="unsaved", changed=updated != "UPDATE 0"
        )

    now = datetime.now(UTC)
    async with as_user(pool, user.id) as conn, conn.transaction():
        if body.payload is None and not body.script:
            # **收藏发生在一个没有房源数据的页面上。**「我的收藏」页、推荐位、
            # 分页之后 id 不在当前文档里 —— 收藏这个动作本身是明确的（mutation 带着
            # listingId），缺的只是那份 payload。
            #
            # 库里已经有这条房源就够了：收藏记的是「这个人要这一条」，房源数据是
            # 上一次访问它的详情页时存下的。**没有则拒绝** —— 建一条只有 id 的房源
            # 会让它在看板上显示成一行空白，且永远不会被补全。
            listing_id = _listing_id_from(body)
            known = await conn.fetchval("SELECT 1 FROM listing WHERE id = $1", listing_id)
            if not known:
                raise HTTPException(
                    422,
                    f"{listing_id} is not in the database yet — open the listing page once"
                    " so its details can be captured, then save it.",
                )
        else:
            listing_id, _ = await _upsert(conn, _parse(body), now)
        # 一条语句同时处理三种情况，且没有先查后插的竞态：
        #
        #   没这一行        → 插入，收藏成立
        #   有且已取消      → 状态翻回 active，重新收藏
        #   有且还收藏着    → WHERE 不成立，什么都不发生，不返回行
        #
        # `created_at` **不在 DO UPDATE 里** —— 它记的是第一次收藏的时刻，重新
        # 收藏不该抹掉它。`detected_as` 要更新：重新收藏是一次新的观察。
        changed = await conn.fetchval(
            """
            INSERT INTO favorite
              (user_id, listing_id, created_at, status, status_changed_at, detected_as)
            VALUES ($1,$2,$3,$4,$3,$5)
            ON CONFLICT (user_id, listing_id) DO UPDATE
               SET status            = EXCLUDED.status,
                   status_changed_at = EXCLUDED.status_changed_at,
                   detected_as       = EXCLUDED.detected_as
             WHERE favorite.status = $6
            RETURNING listing_id
            """,
            user.id,
            listing_id,
            now,
            FavoriteStatus.ACTIVE.value,
            body.trigger.value,
            FavoriteStatus.REMOVED.value,
        )

    if changed is None:
        return FavoriteReceipt(listing_id=listing_id, state="saved", changed=False)

    # 新收藏和**重新**收藏都入队。重新收藏是一次重新表达的意图，而且这中间房源
    # 可能已经变了；真没变的话 §5.1.4 的复用计划会把该跳的阶段跳掉，不会白花钱。
    #
    # 入队放在事务外：队列可能是 Service Bus（跨系统），把它拉进数据库事务里只会
    # 得到一个两阶段提交的假象 —— 真出错时该重来的是入队，不是那一行收藏。
    run_id = f"run_{now:%Y%m%dT%H%M%S}_{uuid4().hex[:6]}"
    await queue.enqueue(run_id, listing_id, user_id=user.id)
    return FavoriteReceipt(listing_id=listing_id, state="saved", changed=True, run_id=run_id)
