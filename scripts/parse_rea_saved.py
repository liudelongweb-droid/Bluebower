"""解析**手动另存**的 realestate.com.au 页面 → NormalizedListing。

    uv run python scripts/parse_rea_saved.py "C:\\path\\to\\saved-pages"

**边界**：本脚本只读磁盘上的文件，**从不发请求到 REA**。页面由人在浏览器里
正常浏览并另存（§2.2：站点由 Kasada 保护，自动化访问被明确排除）。
另存的 HTML 与提取结果都不进版本库（见 .gitignore 的 `data/rea-raw/`）。

**为什么解析 `window.ArgonautExchange` 而不是 `application/ld+json`**：

  实测发现页面里的 `ld+json` 是**过期的** —— REA 是 SPA，`<head>` 里的 schema.org
  标记由服务端首次渲染，客户端路由跳转时不更新。从房源 A 点进房源 B 保存下来，
  head 里留的仍是 A 的地址和 id，而 `.details.listing` 是 B 的。

  照 `ld+json` 解析会拼出「A 的地址 + B 的价格描述」这种科学怪人记录，而且
  **不会报错** —— 两边都是合法 JSON。所以那个看起来最干净、最标准化的来源，
  恰恰是这个页面里最不可信的。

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
    price_display = (node.get("price") or {}).get("display")

    # 区间取中值填 asking_price（硬过滤要它），原文进 price_guide_text（模型看它）。
    # 见 _parse_price 的说明 —— 留 None 会让预算上限完全失效。
    exact = _parse_price(price_display)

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
        p
        for p in directory.rglob("*.html")
        if not any(part.endswith("_files") for part in p.parts)
    )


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
    if main := _to_listing(details.get("listing") or {}):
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
        log.info(
            "  %-34s %s | %d床%.0f卫 %ssqm | %-20s | %s",
            listing.address[:34],
            (listing.price_guide_text or "—").ljust(23),
            listing.beds,
            listing.baths,
            listing.land_size_sqm or "?",
            (listing.agency or "—")[:20],
            desc,
        )


if __name__ == "__main__":
    main()
