"""为一批候选组装 `DerivedFacts`。design.md §3.1 / §5。

**为什么不在 `_dispatch` 里逐个候选做**：两个数据源的成本结构完全不同。

  学区   本地点查，实测 0.2ms / 6 次 —— 逐个做无所谓
  路由   矩阵接口**按元素计费**，一次请求覆盖全部候选 × 一个目的地

逐个候选调路由不只是慢，是把 1 次请求变成 N 次，费用与延迟同步放大。所以整批
在 dispatch 之前算好，再按 listing_id 分发下去。

这也是「执行用代码」那条线的位置：查什么、查几次、查不到怎么办，全是确定性决策，
不需要模型参与。
"""

from __future__ import annotations

import logging

import httpx
from bluebower_collector import (
    ZoneIndex,
    fetch_travel_matrix,
    fill_gaps,
    find_parcels,
    geocode_addresses,
)
from bluebower_contracts import (
    NEEDS_COORDINATES,
    NEEDS_ZONE_LOOKUP,
    CriterionSet,
    ProximityCriterion,
)
from bluebower_curator import DerivedFacts
from bluebower_memory import Repo
from bluebower_telemetry import InstrumentedAnthropic

log = logging.getLogger(__name__)


async def derive_facts(
    repo: Repo,
    criteria: CriterionSet,
    listing_ids: list[str],
    *,
    zones: ZoneIndex | None = None,
    routes_api_key: str | None = None,
    geocode_api_key: str | None = None,
    client: InstrumentedAnthropic | None = None,
) -> dict[str, DerivedFacts]:
    """整批候选 → 每个 listing_id 的 `DerivedFacts`。

    没有坐标的房源仍然返回一个空 `DerivedFacts`：那样 proximity 与 within_zone
    落在 `UNKNOWN` 上，而不是**从判定列表里消失** —— 后者会让
    `aggregate_fit` 把那条准则当成「不存在」而非「判不了」，两者对分母的影响不同。
    """
    facts = {listing_id: DerivedFacts() for listing_id in listing_ids}

    kinds = {c.kind for c in criteria.criteria}
    # 集合来自契约，不在这里硬编码 —— 加 zone_quality 时这两处正是漏掉的地方，
    # 而漏掉的表现是学区不查、准则静默判 UNKNOWN、权重悄悄退出分母。
    needs_geo = bool(kinds & NEEDS_COORDINATES)
    if not needs_geo:
        return facts

    points = await repo.coordinates_for(listing_ids)

    # ── 缺坐标的先补一次（§3.2）
    #
    # 从搜索结果页进来的房源**没有坐标** —— 实测那一页 24 条全无，而详情页有。
    # 补齐必须发生在**这里**，也就是评分之前：坐标存在 `listing` 上而不在快照字段
    # 里，事后补上不会触发失效重评，那条房源会永远停在缺一半权重（proximity +
    # within_zone）的分数上。
    #
    # 整批一次，与路由矩阵同一个理由：地理编码按请求计费。
    if geocode_api_key:
        gaps = await repo.addresses_without_coordinates(listing_ids)
        if gaps:
            found = await geocode_addresses(gaps, api_key=geocode_api_key)
            if found:
                await repo.save_coordinates(found)
                points = {**points, **found}

    await _fill_land_sizes(repo, listing_ids, points, facts, client=client)

    missing = len(listing_ids) - len(points)
    if missing:
        log.warning(
            "%d/%d 个候选没有坐标 —— 它们的地理类准则将记为 UNKNOWN", missing, len(listing_ids)
        )
    if not points:
        return facts

    # ── 学区：本地点查
    wants_zones = bool(kinds & NEEDS_ZONE_LOOKUP)
    if zones is not None and wants_zones:
        for listing_id, (latitude, longitude) in points.items():
            hits = zones.lookup(latitude, longitude)
            # 查过但没命中要留下**空列表**而不是 None：前者是「这个坐标不在任何
            # 学区内」（一个关于房子的事实），后者是「没查过」。两者的判定不同。
            facts[listing_id].school_zones = [zone.school_name for zone in hits]
            facts[listing_id].school_zone_year = hits[0].boundary_year if hits else None
    elif wants_zones:
        log.info("准则集含学区类准则但未提供学区索引 —— 这些准则将记为 UNKNOWN")

    # ── 路由：每条 proximity 准则一次矩阵请求
    proximity = [c for c in criteria.criteria if isinstance(c, ProximityCriterion)]
    if proximity:
        # 局部名叫 http：`client` 是这个函数的参数（模型客户端），遮蔽它会让
        # 「谁是哪个 client」变成读代码时要回头确认的事。
        async with httpx.AsyncClient() as http:
            for criterion in proximity:
                quotes = await fetch_travel_matrix(http, points, criterion, api_key=routes_api_key)
                for listing_id, quote in quotes.items():
                    facts[listing_id].travel_minutes[criterion.key] = quote.minutes
                if quotes:
                    log.info(
                        "proximity %r: %d/%d 条候选取到行程时间",
                        criterion.key,
                        len(quotes),
                        len(points),
                    )

    return facts


async def _fill_land_sizes(
    repo: Repo,
    listing_ids: list[str],
    points: dict[str, tuple[float, float]],
    facts: dict[str, DerivedFacts],
    *,
    client: InstrumentedAnthropic | None,
) -> None:
    """土地面积的三层补齐。**顺序不能反，因为来源的可信度不同。**

        ① 地籍   坐标 → Vicmap 地块 → 反算面积。登记事实，免 key，一次点查
        ② 文案   中介文案里那句「Set on a generous 492sqm allotment」，模型来读
        ③ 记账   仍然缺的，把**查过什么**写进 `facts.unresolved`，不填值

    地籍在前是因为它是登记事实，而文案是卖方措辞：59 Fairview 的 red flag 里那句
    「558 sqm approx. 只来自营销文案、未经核实」正是这个顺序存在的理由 —— 若地籍
    查出 542，那 558 就该被替换，不是反过来。

    ⚠️ **第三层绝不发明值。** 要求模型「保证字段齐全」时它一定交得出一个数，而那个
    数与真值长得一模一样，会一路进 fit 分、进 eval、进 golden set。这里宁可让 land
    准则判 UNKNOWN 退出加权分母（那是对的），只把「地籍没有、文案也没有」这句
    话记下来 —— 它会变成用户看到的证据。

    与补坐标同一处、同一个理由：面积存在 `listing` 上而不在快照里，事后补不会触发
    失效重评，所以必须在评分**之前**补齐。
    """
    gaps = await repo.listings_missing_land_size(listing_ids)
    if not gaps:
        return

    # ── ① 地籍
    found: dict[str, int] = {}
    with_points = {lid: points[lid] for lid in gaps if lid in points}
    if with_points:
        try:
            async with httpx.AsyncClient() as http:
                parcels = await find_parcels(http, with_points)
            found = {lid: parcel.area_sqm for lid, parcel in parcels.items()}
        except (httpx.HTTPError, RuntimeError):
            # `find_parcels` 全空时会抛 —— 那是「轴序写反或图层改名」的哨兵，不是
            # 「这些房子没有地块」。补不到不该让整轮评分挂掉。
            log.warning("Vicmap 地籍查询失败，土地面积改由文案兜底", exc_info=True)
    if found:
        await repo.save_land_sizes(found)
        log.info("地籍补到 %d/%d 条土地面积", len(found), len(gaps))

    # ── ② 文案（只对地籍没补到的调模型）
    still = [lid for lid in gaps if lid not in found]
    if still and client is not None:
        filled: dict[str, int] = {}
        for listing_id in still:
            listing, _ = await repo.load_listing(listing_id)
            outcome = await fill_gaps(listing, client=client)
            if outcome.listing.land_size_sqm:
                filled[listing_id] = int(outcome.listing.land_size_sqm)
        if filled:
            await repo.save_land_sizes(filled)
            log.info("文案补到 %d/%d 条土地面积", len(filled), len(still))
        still = [lid for lid in still if lid not in filled]

    # ── ③ 记账，不填值
    for listing_id in still:
        tried = ["the listing payload"]
        tried.append(
            "the Vicmap parcel register"
            if listing_id in with_points
            else "no coordinate to look up"
        )
        if client is not None:
            tried.append("the agent's own copy")
        facts[listing_id].unresolved["land_size_sqm"] = (
            "land size is not stated anywhere we can check — tried: " + ", ".join(tried)
        )
