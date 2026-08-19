"""接收 Chrome 扩展抓到的 REA 房源 payload，落盘并解析出来看一眼。

    uv run python scripts/ingest_dev_server.py

**这是验证数据通路的临时件，不是产品的一部分** —— 不写数据库、不做认证。
它要回答的问题只有一个：活页面上拿到的 payload，和手动另存页面里的是不是同一形状。
所以解析**完全复用** `parse_rea_saved.py`，一行都不重写；两边解析结果对得上，
才说明扩展这条路能替掉手工另存。

原始 payload 落在 `data/rea-raw/live/`（`.gitignore` 已覆盖 `data/rea-raw/`）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from bluebower_contracts import NormalizedListing

sys.path.insert(0, str(Path(__file__).parent))
from parse_rea_saved import _description, _extract_blob, _to_listing, _unwrap

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("ingest")

HOST, PORT = "127.0.0.1", 8848
RAW_DIR = Path(__file__).parent.parent / "data" / "rea-raw"
VIEWS_PATH = RAW_DIR / "views.jsonl"
SNAPSHOT_DIR, FAVOURITE_DIR = RAW_DIR / "snapshots", RAW_DIR / "favorites"
"""三层，各自回答一个问题 —— **重的内容与轻的事件分开**。

    views.jsonl   时间戳 + id + url，每次浏览一行     「看过几次、什么时候」
    snapshots/    完整 payload，内容变了才存一份       「那时候它长什么样」
    favorites/    一房一份                             「哪些在我的清单里」

按浏览次数存完整 payload 的代价是实打实的：一份 64 KB，同一套房子看十次就是
640 KB，而十份里通常只有一两份内容真的不同。拆开之后浏览计数几乎不花钱，
内容变化仍然一次不落。

这三层与库里的形状一一对应：`browse_event` / append-only 的 `listing_snapshot` /
`favorite`。开发接收器先按同一个模型落盘，接进数据库时不用重新想一遍。"""

# 请求体是整段内联 <script>，实测 76 KB 量级。留 8 MB 上限只为挡住畸形的
# Content-Length —— 正常请求离这个数差两个数量级。
MAX_BODY = 8 * 1024 * 1024


class Rejected(Exception):
    """解析不了或对不上号。带着要回给客户端的状态码。"""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


def _parse(message: dict[str, Any]) -> tuple[NormalizedListing, dict[str, Any]]:
    """一条消息里的内联脚本 → (契约模型, 原始 payload)。"""
    blob = _extract_blob(message.get("script") or "")
    if blob is None:
        raise Rejected(422, "no ArgonautExchange in script")
    payload = _unwrap(blob)
    if payload is None:
        raise Rejected(422, "no details node in payload")

    node = (payload.get("details") or {}).get("listing") or {}
    listing = _to_listing(node)
    if listing is None:
        raise Rejected(422, "listing node missing address")

    # 一致性校验：URL 尾部的 id 与 payload 里的 id。
    # 另存路径上这一条比的是文件名，那是当时唯一的锚点；活页面有 URL，
    # 而 URL 不会被人手改名，所以这里比 id 更可靠。
    expected = message.get("listingId")
    if expected and str(node.get("id")) != str(expected):
        raise Rejected(409, f"URL says {expected}, payload says {node.get('id')}")

    return listing.model_copy(update={"description": _description(payload)}), payload


def _slug(listing: NormalizedListing) -> str:
    return re.sub(r"[^\w-]+", "-", listing.address)[:60]


def _digest(payload: dict[str, Any]) -> str:
    """payload 的内容指纹。`sort_keys` 是必需的 —— JSON 对象无序，同一份数据在
    两次请求里键序可能不同，不排序会把相同内容判成不同。"""
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _log_view(listing: NormalizedListing, message: dict[str, Any]) -> int:
    """追加一条浏览记录，返回这套房子累计被看过几次。

    jsonl 而不是一堆小文件：这是**只追加、按行读**的事件流，正是 jsonl 的形状。
    """
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {
            "at": datetime.now(UTC).isoformat(),
            "listing_id": listing.source_id,
            "address": listing.address,
            "url": message.get("url"),
        }
    )
    with VIEWS_PATH.open("a", encoding="utf-8") as handle:
        print(line, file=handle)

    needle = f'"listing_id": "{listing.source_id}"'
    return sum(1 for row in VIEWS_PATH.read_text(encoding="utf-8").splitlines() if needle in row)


def _record(path: Path, message: dict[str, Any], payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "url": message.get("url"),
                "captured_at": message.get("capturedAt"),
                "trigger": message.get("trigger"),
                "payload": payload,
            }
        ),
        encoding="utf-8",
    )
    return path


def _store_snapshot(
    listing: NormalizedListing, message: dict[str, Any], payload: dict[str, Any]
) -> Path | None:
    """房源内容的快照 —— **新的或变了的才存**，已有完全相同的一份则返回 None。

    文件名里带内容指纹，于是「这套房子有过几种样子」在目录列表里直接看得见，
    而重复的浏览不产生任何新文件。

    ⚠️ 不能退化成「只在第一次见到时存」。房源会改价、换主图、下架，而降价检测
    （偏好里的 `price_drop_pct` / `price_drop_abs_aud`）要的正是这些变化。实测同一
    条房源六天里换过主图，payload 从 61,579 涨到 64,446 字节 —— 只存首次就看不到。
    """
    path = SNAPSHOT_DIR / f"{listing.source_id}-{_slug(listing)}-{_digest(payload)[:12]}.json"
    return None if path.exists() else _record(path, message, payload)


def _store_favorite(
    listing: NormalizedListing, message: dict[str, Any], payload: dict[str, Any]
) -> Path | None:
    """收藏 —— **一套房子一份。**已有则跳过，返回 None。

    收藏是**状态**（"这套在我的清单里"），不是流水。同一页反复打开、REA 客户端
    补上收藏态、取消后又加回来，说的都是同一件事。

    文件名不带时间戳，一房一份的约束因此在目录列表里直接看得见。已存在就不覆盖，
    保住的是"第一次收藏是什么时候"；房源的最新样子在 `snapshots/` 里，不靠这里保鲜。
    """
    path = FAVOURITE_DIR / f"{listing.source_id}-{_slug(listing)}.json"
    return None if path.exists() else _record(path, message, payload)


def _describe(listing: NormalizedListing) -> str:
    return (
        f"{listing.address[:38]:<38} {(listing.price_guide_text or '—')[:40]} | "
        f"{listing.beds}床{listing.baths:.0f}卫 {listing.land_size_sqm or '?'}sqm | "
        f"{len(listing.image_templates):2}图 {len(listing.floorplan_templates)}户型 | "
        f"{listing.agency or '—'} | "
        f"{f'{len(listing.description)} 字符描述' if listing.description else '无描述'}"
    )


def _reply(listing: NormalizedListing, recorded: str, **extra: Any) -> dict[str, Any]:
    return {
        **extra,
        "ok": True,
        "recorded": recorded,
        "address": listing.address,
        "source_id": listing.source_id,
        "has_description": bool(listing.description),
        "has_geocode": listing.latitude is not None,
        "images": len(listing.image_templates),
    }


def _handle_listing(message: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    listing, payload = _parse(message)
    views = _log_view(listing, message)
    path = _store_snapshot(listing, message, payload)
    log.info("%s", _describe(listing))
    log.info(
        "        坐标 %s, %s | 第 %d 次浏览 | %s",
        listing.latitude,
        listing.longitude,
        views,
        f"新快照 {path.name}" if path else "内容与已有快照相同，未落盘",
    )
    return 200, _reply(listing, "captured", views=views, snapshot=path is not None)


def _handle_favorite(message: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """REA 自己那颗收藏星的状态变更。

    **取消收藏不带 payload** —— 它是一条状态变更，不是一份快照。所以这里不解析，
    只记一行；将来接进数据库时它对应的是删一行，同样不需要房源内容。
    """
    if message.get("state") == "unsaved":
        log.info("☆ 取消收藏  %s", message.get("url"))
        return 200, {"ok": True, "recorded": "unfavorited"}

    listing, payload = _parse(message)
    path = _store_favorite(listing, message, payload)
    # trigger 区分「用户刚点的」和「打开页面时就已经是收藏态」。后者在装扩展之前
    # 就收藏过的房源上会大量出现，混为一谈会让「今天收藏了几套」这个数字失真。
    trigger = message.get("trigger") or "?"
    if path is None:
        log.info("★ 收藏（%s）  %s —— 已收藏过，跳过", trigger, listing.address)
        return 200, _reply(listing, "already favorited")
    log.info("★ 收藏（%s）  %s", trigger, _describe(listing))
    log.info("        → %s", path.name)
    return 200, _reply(listing, "favorited")


def _handle(message: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """一条抓取消息 → (HTTP 状态, 响应体)。"""
    try:
        if message.get("type") == "bb:favorite":
            return _handle_favorite(message)
        return _handle_listing(message)
    except Rejected as exc:
        return exc.status, {"ok": False, "error": exc.reason}


class Handler(BaseHTTPRequestHandler):
    def _respond(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        # 扩展的 service worker 带 host_permissions 发请求本不受 CORS 约束，但
        # `Content-Type: application/json` 不在安全列表里，Chrome 仍可能先发一次
        # 预检。开着省得为这个排查半天 —— 只有本地开发件会这样，产品端不需要。
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        self._respond(204, {})

    def do_POST(self) -> None:
        if self.path != "/ingest":
            self._respond(404, {"ok": False, "error": "unknown path"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._respond(413, {"ok": False, "error": f"bad Content-Length {length}"})
            return
        try:
            message = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            self._respond(400, {"ok": False, "error": f"bad JSON: {exc}"})
            return
        try:
            status, body = _handle(message)
        except Exception as exc:  # 开发件：一条房源解析炸了不该把接收器带走
            log.exception("解析失败")
            status, body = 500, {"ok": False, "error": repr(exc)}
        self._respond(status, body)

    def log_message(self, format: str, *args: Any) -> None:
        """静音默认的 access log —— 每条请求两行噪音会淹掉上面的解析结果。"""


def main() -> None:
    log.info("接收器在 http://%s:%d/ingest 等着；原始 payload 落在 %s", HOST, PORT, RAW_DIR)
    log.info("浏览器里打开任意 realestate.com.au 房源页即可。Ctrl-C 停止。")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
