"""解析**手动另存**的 realestate.com.au 页面 → NormalizedListing。

    uv run python scripts/parse_rea_saved.py "C:\\path\\to\\saved-pages"

**边界**：本脚本只读磁盘上的文件，**从不发请求到 REA**。页面由人在浏览器里
正常浏览并另存（§2.2：站点由 Kasada 保护，自动化访问被明确排除）。
另存的 HTML 与提取结果都不进版本库（见 .gitignore 的 `data/rea-raw/`）。

**为什么解析 `window.ArgonautExchange` 而不是 `application/ld+json`**：

  实测发现页面里的 `ld+json` 是**过期的** —— REA 是 SPA，`<head>` 里的 schema.org
  标记由服务端首次渲染，客户端路由跳转时不更新。从房源 A 点进房源 B 保存下来，
  head 里留的仍是 A 的地址和 id。

  照 `ld+json` 解析会拼出「A 的地址 + B 的价格描述」这种科学怪人记录，而且
  **不会报错** —— 两边都是合法 JSON。

⚠️ **`ArgonautExchange` 得的是同一种病，这里原先的结论只对了一半。**

  它同样是服务端首屏写入的内联 `<script>`，同样不随客户端路由更新。站内点击
  跳转到房源 B 再另存，标题、URL、文件名**全都正确变成 B**，但内联数据仍是 A。
  实测七个文件名互不相同的页面，解析出的主房源全是同一条（`8 Jolie Vue Road`）。
  七分之六的数据根本不在文件里 —— 不是解析漏了，是压根没保存下来。

  这类错误最坏的地方是**静默通过**：字段齐全、类型正确、去重后条数看着也合理。
  所以 `parse_saved_page` 里加了文件名与主房源地址的一致性校验（见该函数）。

  **正确的另存方式**：每个房源页面按 F5 刷新（触发一次完整文档请求 = 重新 SSR）
  后再另存；不要在站内点击跳转后直接另存。存「网页，仅 HTML」即可 ——
  描述与坐标都在内联 payload 里，不依赖任何子资源。

`ArgonautExchange` 是三层嵌套的转义 JSON（对象 → `urqlClientCache` 字符串 →
每个 cache entry 的 `data` 字符串），逐层 `json.loads` 剥开。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bluebower_contracts import ListingStatus, NormalizedListing, PropertyType

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("rea")

_ANCHOR = "window.ArgonautExchange="


def _extract_blob(html: str) -> dict[str, Any] | None:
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


def _unwrap(blob: dict[str, Any]) -> dict[str, Any] | None:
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


def _to_listing(node: dict[str, Any]) -> NormalizedListing | None:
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


def _description(payload: dict[str, Any]) -> str | None:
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


def iter_listing_pages(directory: Path) -> list[Path]:
    """只挑真正的房源页。

    浏览器「保存完整网页」会把广告、追踪像素、iframe 一并存进 `<页面名>_files/`
    —— 实测一个页面带出 340+ 个 `.html` 子资源（`activityi.html`、`r.html`、
    `saved_resource.html` 之类）。全都扫一遍会刷满警告且毫无收获。
    """
    return sorted(
        p for p in directory.rglob("*.html") if not any(part.endswith("_files") for part in p.parts)
    )


def _address_from_filename(path: Path) -> str | None:
    """从 REA 的默认另存文件名里取出 shortAddress。

        `8 Jolie Vue Road, Balwyn North, Vic 3104 - House for Sale - realestate.com.au.html`
         ^^^^^^^^^^^^^^^^ 第一个逗号之前

    文件名被改过（认不出 `realestate.com.au` 这段）就返回 None —— 校验放弃总好过
    误报，因为误报会让人开始忽略这条日志。
    """
    if "realestate.com.au" not in path.name:
        return None
    head = path.stem.split(",")[0].strip()
    return head or None


def _norm_address(value: str) -> str:
    """比地址只看「压掉空白 + 忽略大小写」—— 单位号写法（`2/14` vs `2 / 14`）
    在同一个来源内部是一致的，不需要更聪明的归一化。"""
    return " ".join(value.split()).casefold()


def parse_saved_page(html_path: Path) -> list[NormalizedListing]:
    """一个页面 → 主房源 + relatedListings。主房源带描述，附带的没有。"""
    blob = _extract_blob(html_path.read_text(encoding="utf-8", errors="replace"))
    if blob is None:
        log.warning("%s: 没找到 ArgonautExchange", html_path.name)
        return []
    payload = _unwrap(blob)
    if payload is None:
        log.warning("%s: ArgonautExchange 里没有 details 节点", html_path.name)
        return []

    out: list[NormalizedListing] = []
    details = payload.get("details") or {}
    main_node = details.get("listing") or {}

    # ── 陈旧 payload 检测（见模块 docstring 的 ⚠️ 段）
    #
    # 站内点击跳转后另存，文件名会正确地变成新房源，内联数据却停在首屏那一条。
    # 不校验的话整页会被当成合法数据收下 —— 七个页面产出同一条房源且不报错。
    # 这里宁可整页丢弃：related 条目来自同一份陈旧 payload，同样不可信。
    expected = _address_from_filename(html_path)
    actual = ((main_node.get("address") or {}).get("display") or {}).get("shortAddress")
    if expected and actual and _norm_address(expected) != _norm_address(actual):
        log.error(
            "%s: 内联数据是「%s」的，与文件名对不上 —— 整页丢弃。\n"
            "        这是站内点击跳转后另存造成的。请打开该房源页按 F5 刷新"
            "（触发重新 SSR）后再另存，存「网页，仅 HTML」即可。",
            html_path.name,
            actual,
        )
        return []

    if main := _to_listing(main_node):
        out.append(main.model_copy(update={"description": _description(payload)}))
    for item in (details.get("relatedListings") or {}).get("items") or []:
        if related := _to_listing(item):
            out.append(related)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()

    pages = iter_listing_pages(args.directory)
    log.info("房源页 %d 个", len(pages))

    # 同一条房源会在多个页面出现（每页都带 relatedListings），按 source_id 去重。
    # 保留描述最长的那份 —— 主房源有 2000+ 字符文案，作为 related 出现时没有。
    best: dict[str, NormalizedListing] = {}
    for page in pages:
        for listing in parse_saved_page(page):
            prior = best.get(listing.source_id)
            if prior is None or len(listing.description or "") > len(prior.description or ""):
                best[listing.source_id] = listing

    log.info("去重后 %d 条房源:", len(best))
    for listing in sorted(best.values(), key=lambda item: item.address):
        desc = f"{len(listing.description)} 字符描述" if listing.description else "无描述"
        # 图片数要能一眼看到：取图失败是**静默**的（键路径变了就是空列表），
        # 不打出来就只能等前端一片空白时才发现。
        photos = f"{len(listing.image_templates):2} 图" if listing.image_templates else " 无图"
        # 户型图常常是 0 张（中介没上传），所以「0」本身是有效信息，不是异常 ——
        # 但键路径变了同样会给出 0，两者在日志里长得一样。列出来至少能看出
        # 「所有房源都是 0」这种一眼可疑的整体形态。
        plans = f"{len(listing.floorplan_templates)} 户型"
        log.info(
            "  %-34s %s | %d床%.0f卫 %ssqm | %s %s | %-20s | %s",
            listing.address[:34],
            (listing.price_guide_text or "—").ljust(23),
            listing.beds,
            listing.baths,
            listing.land_size_sqm or "?",
            photos,
            plans,
            (listing.agency or "—")[:20],
            desc,
        )


if __name__ == "__main__":
    main()
