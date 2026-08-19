"""解析**手动另存**的 realestate.com.au 页面 → NormalizedListing。

    uv run python scripts/parse_rea_saved.py "C:\\path\\to\\saved-pages"

**边界**：本脚本只读磁盘上的文件，**从不发请求到 REA**。页面由人在浏览器里
正常浏览并另存（§2.2：站点由 Kasada 保护，自动化访问被明确排除）。
另存的 HTML 与提取结果都不进版本库（见 .gitignore 的 `data/rea-raw/`）。

**为什么解析 `window.ArgonautExchange` 而不是 `application/ld+json`**：

  ld+json 里只有两块：一个 `Residence`（地址 + 名称）和一个开放看房的 `Event`。
  价格、房型、地块面积、坐标、图片模板、中介文案 —— 契约需要的字段一条都不供。
  `ArgonautExchange` 是同一篇服务端渲染文档里的 hydration payload，页面上看得到的
  东西都在里面。

  ⚠️ 这里原先写的是「ld+json 是过期的，REA 是 SPA」。**不成立**：页面是服务端
  渲染的，ld+json 与内联 payload 随同一篇文档一起产出，实测 6 页两者都与文件名
  一致。留着这行是为了别再从当时那批另存结果里重新推出同一个错误结论。

**另存的操作要求**：每个房源页面单独打开、按 F5 刷新后再另存。存「网页，仅 HTML」
即可 —— 描述与坐标都在内联 payload 里，不依赖任何子资源。

解析本身在 `bluebower_collector.rea_payload` 里 —— 它被另存页面、扩展的开发接收器、
以及 API 的 ingest 端点三处共用。本脚本只负责「一个目录的另存 HTML」这件事：
挑出真正的房源页、校验文件名与内容是否一致、去重、打印。
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from bluebower_collector import (
    description_from,
    extract_blob,
    listing_from_node,
    unwrap,
)
from bluebower_contracts import NormalizedListing

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("rea")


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
    blob = extract_blob(html_path.read_text(encoding="utf-8", errors="replace"))
    if blob is None:
        log.warning("%s: 没找到 ArgonautExchange", html_path.name)
        return []
    payload = unwrap(blob)
    if payload is None:
        log.warning("%s: ArgonautExchange 里没有 details 节点", html_path.name)
        return []

    out: list[NormalizedListing] = []
    details = payload.get("details") or {}
    main_node = details.get("listing") or {}

    # ── 文件名与内联数据的一致性校验
    #
    # 挡的是**另存操作**存错文档（文件名是这一条，文档里是另一条），不是解析问题。
    # 人手一页页地存，存错是会发生的，而且**静默通过**：字段齐全、类型正确、
    # 去重后条数看着也合理，只是内容属于另一套房子。
    # 对不上就整页丢弃：related 条目来自同一份 payload，同样不是这一页的。
    expected = _address_from_filename(html_path)
    actual = ((main_node.get("address") or {}).get("display") or {}).get("shortAddress")
    if expected and actual and _norm_address(expected) != _norm_address(actual):
        log.error(
            "%s: 内联数据是「%s」的，与文件名对不上 —— 整页丢弃。\n"
            "        请单独打开该房源页、按 F5 刷新后重新另存（「网页，仅 HTML」）。",
            html_path.name,
            actual,
        )
        return []

    if main := listing_from_node(main_node):
        out.append(main.model_copy(update={"description": description_from(payload)}))
    for item in (details.get("relatedListings") or {}).get("items") or []:
        if related := listing_from_node(item):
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
