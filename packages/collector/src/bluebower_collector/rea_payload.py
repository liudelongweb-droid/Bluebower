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
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bluebower_contracts import ListingStatus, NormalizedListing, PropertyType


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
            if isinstance(payload, dict) and "details" in payload:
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

    exact, price_display = _resolve_price(price_node)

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
        status=ListingStatus.STILL_LISTED,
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


def parse_page(text: str) -> ParsedPage:
    """一段含 `window.ArgonautExchange=` 的文本 → 主房源 + 原始 payload。

    三种失败各有各的 `reason`，因为它们指向完全不同的原因：

        no-anchor    这段文本里根本没有那个内联脚本 —— 多半不是房源详情页
        no-details   有脚本但没有 details 节点 —— 页面结构变了
        no-address   有房源节点但缺地址 —— 数据本身不完整

    合成一个「解析失败」会让排查从"看一眼日志"变成"下载页面自己剥"。
    """
    blob = extract_blob(text)
    if blob is None:
        raise PayloadError("no-anchor")
    payload = unwrap(blob)
    if payload is None:
        raise PayloadError("no-details")
    return parse_payload(payload)
