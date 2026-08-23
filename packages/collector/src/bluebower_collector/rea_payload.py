"""realestate.com.au 的内联 hydration payload → `NormalizedListing`。

**这份逻辑原先长在 `scripts/parse_rea_saved.py` 里。** 抬进包里的理由很具体：
`scripts/` 不是可安装包，而现在有三个调用方要用它 —— 另存页面的脚本、开发期的
ingest 接收器、以及 API 的 ingest 端点。抬不上来的话，API 那一侧只能重写一份，
而这份逻辑里每一条分支都是实测出来的（价格取值顺序、`media.images` 才是正确的
键路径、区间取中值），复制一份必然漂移。

**边界没有变**：本模块只吃字符串，**从不发请求到 REA**。字符串从哪来是调用方的事
——人工另存的 HTML，或浏览器扩展从当前页面 DOM 里读到的内联 `<script>`。

`ArgonautExchange` 是三层嵌套的转义 JSON（对象 → `urqlClientCache` 字符串 →
每个 cache entry 的 `data` 字符串），逐层 `json.loads` 剥开。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from bluebower_contracts import ListingStatus, NormalizedListing, PropertyType

log = logging.getLogger(__name__)


class PayloadError(ValueError):
    """解析不出房源。`reason` 是稳定的短串，调用方据此决定回什么状态码。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """一页解析出来的东西。"""

    listing: NormalizedListing
    """主房源，描述已填。"""
    payload: dict[str, Any]
    """剥完三层之后的 GraphQL 响应体。整份留着 —— 落盘的是它，不是契约模型：
    契约会随产品演进增删字段，而原始 payload 是当时那一刻的事实。"""
    source_id: str | None
    """payload 里的房源 id。调用方拿它与 URL / 文件名比对，确认这份数据确实
    属于它以为的那条房源。"""


_ANCHOR = "window.ArgonautExchange="


def extract_blob(html: str) -> dict[str, Any] | None:
    """括号配对切出 `window.ArgonautExchange={...}` —— 正则处理不了嵌套。"""
    if (anchor := html.find(_ANCHOR)) < 0:
        return None
    start = anchor + len(_ANCHOR)
    depth, i, in_str, esc = 0, start, False, False
    while i < len(html):
        ch = html[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(html[start : i + 1])
        i += 1
    return None


def unwrap(blob: dict[str, Any]) -> dict[str, Any] | None:
    """剥到 GraphQL 响应体。中间两层都是「JSON 字符串套 JSON」。"""
    for widget in blob.values():
        cache_raw = widget.get("urqlClientCache") if isinstance(widget, dict) else None
        if not isinstance(cache_raw, str):
            continue
        for entry in json.loads(cache_raw).values():
            data = entry.get("data")
            payload = json.loads(data) if isinstance(data, str) else data
            # 详情页给 `details`，在售结果页给 `buySearch`，**已售结果页给
            # `soldSearch`** —— 三种文档都要认出来。漏掉 soldSearch 的后果不是报错：
            # 从已售搜索页点进一条房源（站内跳转，文档没换）再收藏，送上来的是这份
            # 文档，而它会被判成「不是房源页」。
            if isinstance(payload, dict) and (
                "details" in payload or "buySearch" in payload or "soldSearch" in payload
            ):
                return payload
    return None


def _int_or_none(value: Any) -> int | None:
    text = re.sub(r"[^\d.]", "", str(value or ""))
    try:
        return int(float(text))
    except ValueError:
        return None


_MONEY_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*([km])?", re.IGNORECASE)


def _parse_price(display: str | None) -> int | None:
    """把 REA 的价格文案解析成一个可比较的数字。

    **为什么必须解析**：`passes_hard_filter`（§3.4 A 阶段）只在 `asking_price`
    非空时检查预算。REA 上绝大多数房源给的是区间而非确切数字，若原样留 None，
    **预算上限就完全失效** —— 实测一套 $3.9M 的房子会照样进候选池，然后花钱
    去评估一个远超预算的目标。这正是契约里「数值解析留在 collector 层，
    不进模型」那句话要解决的问题。

    区间取**中值**：下界是广告噱头（拍卖市场普遍成交于区间之上），上界又过于
    悲观；中值是唯一对买卖双方都无偏的选择，且 `price_guide_text` 保留原文，
    模型看到的仍是"$1,900,000 - $1,950,000"而不是被我们压成的一个数。

    "Expressions of Interest" / "Contact agent" 这类无数字文案返回 None ——
    那是真的没有价格信息，不是解析失败。
    """
    if not display:
        return None
    values: list[int] = []
    for amount, unit in _MONEY_RE.findall(display):
        try:
            number = float(amount.replace(",", ""))
        except ValueError:
            continue
        if unit and unit.lower() == "m":
            number *= 1_000_000
        elif unit and unit.lower() == "k":
            number *= 1_000
        values.append(int(number))
    if not values:
        return None
    return sum(values) // len(values)


def _resolve_price(price_node: dict[str, Any]) -> tuple[int | None, str | None]:
    """按可信度降序取价格，返回 `(asking_price, price_guide_text)`。

    **顺序是规则，不是实现细节：**

      1. `price.display` —— 中介的明码标价。有数字就用它，不再往下看。
      2. `price.information.formattedDisplay` —— REA 从 price guide 提取的指示价
         （`Indicative price: $1,980,000 - $2,080,000`）。EOI / 拍卖房源走这条。
      3. 都没有 → `None`，由上层决定是否引入**第三方估值**。

    **第三层与前两层性质不同，所以不在本函数里。** 前两条都是 REA 给出的、来自
    卖方的价格信息；第三方估值（Domain API 的 property price estimate —— 已采纳的
    数据源，`DOMAIN_API_KEY` 目前为空）是别人对这套房子的看法，不是要价。把它填进
    `asking_price` 会让「预算上限」这条硬过滤的语义悄悄变成「估值上限」。
    它应当作为**独立的价格信号**进 `compute_divergence` 的三源对账，
    price 准则若要用它，走准则自己的 fallback 并在 evidence 里注明依据更弱。

    **而且实测下来第三层还没有真实需求。** 13 条解析结果里只有 1 条两层都取不到，
    且它是 related 条目 —— 那类 payload 简略到**连 `price.information` 这个键都
    不存在**（与它同样缺 `geocode` 是一个原因）。所以「这套房子查不到价格」几乎总是
    「这套房子还没被单独另存过」，正确的解法是补存一页，而不是引入第三方估值。

    ⚠️ 不读第 2 条的代价不是「少一个字段」，是**排序被系统性带偏**：缺价格的房源
    在 price 准则上判不出来，于是退出归一化分母、躲过那条准则的扣分 —— 而 EOI
    恰恰常对应高价。实测 6 条主房源里 2 条走这条路径，其中一条因此虚高到榜首
    （93.9 / 40% 覆盖），补上指示价后落到第二（73.9 / 60%）。
    """
    display = price_node.get("display")
    if (exact := _parse_price(display)) is not None:
        return exact, display

    indicative = (price_node.get("information") or {}).get("formattedDisplay")
    if indicative and (exact := _parse_price(indicative)) is not None:
        # `**` 是 REA 的 markdown 强调，留着会进 prompt。两段都保留：
        # 「是 EOI」和「指示价多少」对模型是两条不同的信息。
        clean = indicative.replace("**", "").strip()
        return exact, f"{display} — {clean}" if display else clean

    return None, display


def _templated_urls(media: dict[str, Any], key: str) -> list[str]:
    """`media[key][].templatedUrl`，按页面顺序。

    只收模板形式：偶发的定死尺寸 URL 会让展示层的尺寸替换变成无声的空操作 ——
    图照样显示，只是永远是那一个尺寸，而且没有任何地方会报错。
    """
    out: list[str] = []
    for item in media.get(key) or []:
        url = item.get("templatedUrl")
        if isinstance(url, str) and "{size}" in url:
            out.append(url)
    return out


def _image_templates(node: dict[str, Any]) -> list[str]:
    """`media.images[].templatedUrl` —— 房源照片。

    键路径是**实测**出来的，不是猜的：同一张主图在 payload 里出现了四处
    （`MediaOverviewComponent` / `MediaOverviewComponentV2` / `media.mainImage` /
    `media.images[0]`），其中 `details.listing.media.images` 是唯一一处
    「按顺序、完整、且只含房源照片」的列表。组件那两处混着户型图，
    `mainImage` 只有一张。

    实测 6 页每页 11–24 张。
    """
    return _templated_urls(node.get("media") or {}, "images")


def _floorplan_templates(node: dict[str, Any]) -> list[str]:
    """`media.floorplans[].templatedUrl` —— 户型图。

    与照片同一个节点、同一个形状，所以共用 `_templated_urls`。分成两个函数
    而不是加一个参数，是为了让「照片的键路径为什么是这一条」那段实测记录
    留在它该在的地方 —— 那段推理不适用于户型图。

    ⚠️ 一套房通常 0–2 张，且可能一张都没有。空列表是正常状态，不是解析失败。
    """
    return _templated_urls(node.get("media") or {}, "floorplans")


SOLD_PRICE_TYPENAME = "SoldPrice"
"""已售的判据。**认 `__typename`，不认 display 里有没有 `$`。**

REA 的已售页面把成交价放在与要价**同一个** `price.display` 里，只有 `__typename`
不同（在售是 `PriceDisplay` 之类，已售是 `SoldPrice`）。实测 6 Dion Street 的已售
详情页：`price = {"display": "$1,785,000", "__typename": "SoldPrice"}`。

照在售的读法读，成交价会被当成要价存进快照 —— 然后它进硬过滤的预算判断、进
divergence 的偏离度、进 value_score，而 eval 的 `realised_premium` 会因为分子分母
同源而恒等于 0。**全程没有任何一层会报错**，这是这个文件里最贵的一类错误。

不用 display 里的 `$` 判断：价格未公布的成交（EOI、私下）display 里没有数字，
那种情况仍然是已售，只是没有价。
"""

_SOLD_DATE_FORMAT = "%d %b %Y"
"""`dateSold.display` 的形状：`25 Apr 2026`。解析不出来就记 None ——
成交日期缺失不该让整条房源解析失败。"""


def _sold_at(node: dict[str, Any]) -> date | None:
    display = ((node.get("dateSold") or {}).get("display") or "").strip()
    if not display:
        return None
    try:
        return datetime.strptime(display, _SOLD_DATE_FORMAT).replace(tzinfo=UTC).date()
    except ValueError:
        log.warning("认不出的成交日期格式: %s", display)
        return None


def listing_from_node(node: dict[str, Any]) -> NormalizedListing | None:
    """`.details.listing` 或 `relatedListings.items[i]` → 契约模型。"""
    addr = node.get("address") or {}
    display = addr.get("display") or {}
    short = display.get("shortAddress")
    suburb = addr.get("suburb")
    if not short or not suburb:
        return None

    features = node.get("generalFeatures") or {}

    def feat(name: str) -> int:
        return int((features.get(name) or {}).get("value") or 0)

    land = ((node.get("propertySizes") or {}).get("land")) or {}
    price_node = node.get("price") or {}
    price_display = price_node.get("display")

    # REA 自己的地理编码，比事后拿地址去第三方 geocoding 更准且零请求。
    # ⚠️ 只有主房源（`.details.listing`）有这一节，relatedListings 的条目没有 ——
    # 所以每个房源都需要有它自己的一页，这与上面「每页单独 SSR」是同一个要求。
    # 这两列是 proximity / within_zone 两类准则的前提：没有点就无法算通勤时间，
    # 也无法判断是否落在学区多边形内。
    geocode = display.get("geocode") or {}

    # 已售与在售**共用 `price.display`**，靠 `__typename` 分流。见 SOLD_PRICE_TYPENAME。
    sold = price_node.get("__typename") == SOLD_PRICE_TYPENAME
    if sold:
        exact, price_display = None, None
        sold_price = _parse_price(price_node.get("display"))
    else:
        exact, price_display = _resolve_price(price_node)
        sold_price = None

    return NormalizedListing(
        source="rea_saved",
        source_id=str(node.get("id") or short),
        address=display.get("fullAddress") or short,
        suburb=suburb,
        postcode=addr.get("postcode"),
        asking_price=exact,
        price_guide_text=price_display,
        beds=feat("bedrooms"),
        baths=float(feat("bathrooms")),
        carspaces=feat("parkingSpaces"),
        property_type=PropertyType((node.get("propertyType") or {}).get("id") or "house"),
        land_size_sqm=_int_or_none(land.get("displayValue")),
        latitude=geocode.get("latitude"),
        longitude=geocode.get("longitude"),
        image_templates=_image_templates(node),
        floorplan_templates=_floorplan_templates(node),
        description=None,  # 由调用方从 PropertyDescriptionComponent 填入
        agency=(node.get("listingCompany") or {}).get("name"),
        listed_at=datetime.now(UTC),
        status=ListingStatus.SOLD if sold else ListingStatus.STILL_LISTED,
        sold_price=sold_price,
        sold_at=_sold_at(node) if sold else None,
    )


def description_from(payload: dict[str, Any]) -> str | None:
    """营销文案在 PropertyDescriptionComponent.component.summary。

    ⚠️ 别用 `ld+json` 里的 `description` —— 那是模板话术
    （"Join the public auction for this 3 bedroom house..."），不是中介文案。
    Triage（§3.1.1）要的是后者：`deceased estate` / `renovator's delight` 这类措辞。
    """
    node = (
        payload.get("components", {})
        .get("details", {})
        .get("components", {})
        .get("PropertyDescriptionComponent", {})
        .get("component", {})
    )
    summary = node.get("summary")
    return summary if isinstance(summary, str) and summary.strip() else None


def parse_payload(payload: dict[str, Any]) -> ParsedPage:
    """已经剥到 `{"details": {"listing": ...}}` 这一层的 payload → 主房源。

    **两个来源共用这一步。** 一个是服务端渲染文档里的 `ArgonautExchange`（走
    `parse_page`）；另一个是页面客户端路由时自己发出的 GraphQL 响应（浏览器扩展
    拦下来的，外层是 `{"data": {...}}`，由扩展剥掉那一层再送过来）。两者到了这里
    形状相同，于是「怎么读一条房源」只有一份实现。

    ⚠️ **描述不一定在。** 客户端那次查询未必带上
    `PropertyDescriptionComponent`，而首屏文档一定带。所以 `description` 为 None
    是合法结果，不是解析失败 —— 但调用方要知道这份 payload 比首屏那份薄，别拿它
    去覆盖一份更完整的快照。
    """
    node = (payload.get("details") or {}).get("listing") or {}
    listing = listing_from_node(node)
    if listing is None:
        raise PayloadError("no-address")

    source_id = node.get("id")
    return ParsedPage(
        listing=listing.model_copy(update={"description": description_from(payload)}),
        payload=payload,
        source_id=str(source_id) if source_id is not None else None,
    )


def parse_search_results(payload: dict[str, Any]) -> list[ParsedPage]:
    """搜索结果页的 payload → 每条结果一个 `ParsedPage`。

    结果页的 payload 与详情页是**两种形状**：结果在
    `buySearch.results.{exact,surrounding}.items[].listing`，而文案直接挂在
    `listing.description` 上，不在详情页那条
    `components.details.components.PropertyDescriptionComponent` 路径下。

    ## 结果页比想象的完整

    实测一页 24 条：**文案 24/24（1162–3460 字符，完整正文）**、地块面积 24/24、
    图片与户型图 24/24、中介 24/24；价格用 `information` 兜底后 23/24 能解析出金额。

    ⚠️ **唯一缺的是坐标：0/24，且 payload 里任何形态的经纬度都没有。** 缺它
    `proximity` 与 `within_zone` 判 UNKNOWN，按当前权重是 0.5 的分母 ——
    补齐走 `geocode.py`，不是让模型猜。

    `surrounding`（周边 suburb 的结果）与 `exact` 一起返回：它们在 payload 里形状
    相同，而"是否落在目标 suburb"是硬过滤那一层的判断，不该在解析层预先剪掉。
    """
    # 在售与已售的结果页形状相同，只有根键不同（`buySearch` / `soldSearch`）。
    # 已售那份的每条 listing 带 `price.__typename = "SoldPrice"` 与 `dateSold`，
    # 由 `listing_from_node` 分流 —— 这里不需要知道它是哪一种。
    search = payload.get("buySearch") or payload.get("soldSearch") or {}
    results = search.get("results") or {}

    pages: list[ParsedPage] = []
    for group in ("exact", "surrounding"):
        for item in (results.get(group) or {}).get("items") or []:
            node = item.get("listing") if isinstance(item, dict) else None
            if not isinstance(node, dict):
                continue
            listing = listing_from_node(node)
            if listing is None:
                continue  # 地址不全的条目跳过，不是整页失败
            summary = node.get("description")
            source_id = node.get("id")
            pages.append(
                ParsedPage(
                    listing=listing.model_copy(
                        update={
                            "description": summary
                            if isinstance(summary, str) and summary.strip()
                            else None
                        }
                    ),
                    payload={"details": {"listing": node}},
                    source_id=str(source_id) if source_id is not None else None,
                )
            )
    return pages


def parse_page(text: str, *, listing_id: str | None = None) -> ParsedPage:
    """一段含 `window.ArgonautExchange=` 的文本 → 一条房源。

    **两种文档形状都认**，因为用户从两种页面进入同一件事：

        详情页      `details.listing`        —— 就是那一条
        在售结果页  `buySearch.results…`     —— 一页多条，靠 `listing_id` 挑出目标
        已售结果页  `soldSearch.results…`    —— 同上，条目带成交价与成交日期

    结果页那条路是给「在列表页上收藏」用的：用户在卡片上点了星，我们要的就是那
    一条，不是整页。**只挑出被点的那条**，其余丢掉 —— 整页收下来就是在建一份
    REA 的房源库副本，那是另一回事。

    四种失败各有各的 `reason`，因为它们指向完全不同的原因：

        no-anchor     这段文本里根本没有那个内联脚本 —— 多半不是 REA 的页面
        no-details    有脚本但两种形状都不是 —— 页面结构变了
        no-address    有房源节点但缺地址 —— 数据本身不完整
        not-in-page   结果页里没有这个 id —— 多半是翻页后旧文档没更新

    合成一个「解析失败」会让排查从"看一眼日志"变成"下载页面自己剥"。
    """
    blob = extract_blob(text)
    if blob is None:
        raise PayloadError("no-anchor")
    payload = unwrap(blob)
    if payload is None:
        raise PayloadError("no-details")

    if "details" in payload:
        return parse_payload(payload)

    if "buySearch" in payload or "soldSearch" in payload:
        if not listing_id:
            # 结果页有几十条，没有 id 就无从选择。这是调用方的错，不是数据的错。
            raise PayloadError("not-in-page")
        for page in parse_search_results(payload):
            if page.source_id == str(listing_id):
                return page

        # 没解析出来，但**它可能就在这一页上**，只是建不成一条房源。两者要分开：
        # `not-in-page` 指向"文档陈旧了，去刷新"，而这一条指向"这条房源本身残缺"，
        # 刷新多少次都一样。
        #
        # 实测的成因是 REA 的**隐藏地址房源**：`shortAddress` 与 `fullAddress` 都是
        # null，只给 suburb / postcode。契约要求地址，而没有街道地址的房源既无法
        # 地理编码、也无法与 VPSR 的成交记录对上 —— 收进来只是一条对不上任何东西的
        # 记录，所以照样拒掉，只是把原因说清楚。
        results = (payload.get("buySearch") or payload.get("soldSearch") or {}).get("results") or {}
        for group in ("exact", "surrounding"):
            for item in (results.get(group) or {}).get("items") or []:
                node = item.get("listing") if isinstance(item, dict) else None
                if isinstance(node, dict) and str(node.get("id")) == str(listing_id):
                    raise PayloadError("no-address")
        raise PayloadError("not-in-page")

    raise PayloadError("no-details")
