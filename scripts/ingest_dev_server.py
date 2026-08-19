"""接收 Chrome 扩展抓到的 REA 房源 payload，落盘并解析出来看一眼。

    uv run python scripts/ingest_dev_server.py

**这是验证数据通路的临时件，不是产品的一部分** —— 不写数据库、不做认证。
它要回答的问题只有一个：活页面上拿到的 payload，和手动另存页面里的是不是同一形状。
所以解析**完全复用** `parse_rea_saved.py`，一行都不重写；两边解析结果对得上，
才说明扩展这条路能替掉手工另存。

原始 payload 落在 `data/rea-raw/live/`（`.gitignore` 已覆盖 `data/rea-raw/`）。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from parse_rea_saved import _description, _extract_blob, _to_listing, _unwrap

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("ingest")

HOST, PORT = "127.0.0.1", 8848
RAW_DIR = Path(__file__).parent.parent / "data" / "rea-raw" / "live"

# 请求体是整段内联 <script>，实测 76 KB 量级。留 8 MB 上限只为挡住畸形的
# Content-Length —— 正常请求离这个数差两个数量级。
MAX_BODY = 8 * 1024 * 1024


def _handle(message: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """一条抓取消息 → (HTTP 状态, 响应体)。"""
    script = message.get("script") or ""
    url = message.get("url") or ""

    blob = _extract_blob(script)
    if blob is None:
        return 422, {"ok": False, "error": "no ArgonautExchange in script"}
    payload = _unwrap(blob)
    if payload is None:
        return 422, {"ok": False, "error": "no details node in payload"}

    node = (payload.get("details") or {}).get("listing") or {}
    listing = _to_listing(node)
    if listing is None:
        return 422, {"ok": False, "error": "listing node missing address"}

    # 一致性校验：URL 尾部的 id 与 payload 里的 id。
    # 另存路径上这一条比的是文件名，那是当时唯一的锚点；活页面有 URL，
    # 而 URL 不会被人手改名，所以这里比 id 更可靠。
    expected = message.get("listingId")
    if expected and str(node.get("id")) != str(expected):
        return 409, {
            "ok": False,
            "error": f"URL says {expected}, payload says {node.get('id')}",
        }

    listing = listing.model_copy(update={"description": _description(payload)})

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    slug = re.sub(r"[^\w-]+", "-", listing.address)[:60]
    raw_path = RAW_DIR / f"{stamp}-{listing.source_id}-{slug}.json"
    raw_path.write_text(
        json.dumps({"url": url, "captured_at": message.get("capturedAt"), "payload": payload}),
        encoding="utf-8",
    )

    log.info(
        "%-38s %s | %d床%.0f卫 %ssqm | %2d图 %d户型 | %s | %s",
        listing.address[:38],
        (listing.price_guide_text or "—")[:40],
        listing.beds,
        listing.baths,
        listing.land_size_sqm or "?",
        len(listing.image_templates),
        len(listing.floorplan_templates),
        listing.agency or "—",
        f"{len(listing.description)} 字符描述" if listing.description else "无描述",
    )
    log.info("        坐标 %s, %s → %s", listing.latitude, listing.longitude, raw_path.name)

    return 200, {
        "ok": True,
        "address": listing.address,
        "source_id": listing.source_id,
        "has_description": bool(listing.description),
        "has_geocode": listing.latitude is not None,
        "images": len(listing.image_templates),
    }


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
