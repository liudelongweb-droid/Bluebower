"""拿库里的数据组一封 digest，写成 HTML 打开看。design.md §5.2。

    uv run python scripts/preview_digest.py                # 纯文本，最快的一眼
    uv run python scripts/preview_digest.py --html out.html
    uv run python scripts/preview_digest.py --explain      # 连没通知的也列出来

## 这是预览，不是投递

`bluebower_bower` 三层全是纯函数，一行库都不查 —— 拼齐输入是调用方的事，
而这个脚本就是那个调用方。ACS 邮件是 roadmap 阶段 4 的收尾动作（开资源、配域名、
处理投递率），而分区逻辑、紧迫度分级、7 天去重、top-10 闸门才是设计里有意思的
部分，且它们不依赖邮件通道。

## ⚠️ 只读，不写 `notification_state`

真发信时必须把这一轮的 `(时间, 分数, 理由, 两个版本号)` 写回去，否则下一轮的
去重判据全部失效 —— 每天都会是「第一次越线」。预览刻意不写：一次预览不该让
真正的 digest 少提一套房子。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bluebower_bower import (
    Candidate,
    Digest,
    DigestConfig,
    build,
    decide,
    render_html,
    render_text,
    states_after,
)
from bluebower_contracts import NotificationState
from bluebower_memory import create_pool

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("digest")

NEW_LISTING_DAYS = 3
"""挂出来几天内算「新上架」。§5.2 的抓取节奏是每天 1–2 次，所以三天足够覆盖
「你上次看邮件之后出现的」，又不至于让一套房子在新上架区待一周。"""


async def gather(
    conn: Any, now: datetime
) -> tuple[list[Candidate], dict[str, NotificationState], set[str], set[str]]:
    """把判定所需的输入从三张表里拼齐。

    ⚠️ **上一次通知时的要价来自 `notification_state` 的时间戳 + 快照历史**，
    不是「上一条快照」—— 后者会把一次日常重新抓取误判成降价。
    """
    rows = await conn.fetch(
        f"""
        SELECT DISTINCT ON (l.id)
               l.id AS listing_id, l.status, l.first_seen_at,
               s.asking_price, s.auction_date,
               v.fit_score, v.value_score, v.rubric_version,
               ns.last_notified_at, ns.last_notified_fit, ns.last_notified_value,
               ns.last_notified_reason, ns.last_notified_rubric_version,
               ns.last_notified_criterion_set_version,
               lab.fit IS NOT NULL OR lab.note IS NOT NULL AS reviewed,
               w.listing_id IS NOT NULL AS watched,
               l.first_seen_at > now() - interval '{NEW_LISTING_DAYS} days' AS first_seen,
               (SELECT asking_price FROM listing_snapshot hs
                 WHERE hs.listing_id = l.id AND hs.snapshot_at <= ns.last_notified_at
                 ORDER BY hs.snapshot_at DESC LIMIT 1) AS previous_asking_price
        FROM listing l
        JOIN listing_valuation v ON v.listing_id = l.id
        JOIN listing_snapshot s ON s.id = v.listing_snapshot_id
        LEFT JOIN notification_state ns ON ns.listing_id = l.id
        LEFT JOIN listing_label lab ON lab.listing_id = l.id
        LEFT JOIN watchlist w ON w.listing_id = l.id
        WHERE l.status = 'still_listed'
        ORDER BY l.id, v.scored_at DESC
        """
    )

    criteria_version = await conn.fetchval("SELECT max(version) FROM criterion_set")

    candidates: list[Candidate] = []
    states: dict[str, NotificationState] = {}
    watched: set[str] = set()
    first_seen: set[str] = set()
    for r in rows:
        listing_id = r["listing_id"]
        auction = r["auction_date"]
        candidates.append(
            Candidate(
                listing_id=listing_id,
                fit_score=float(r["fit_score"]),
                value_score=float(r["value_score"]),
                rubric_version=r["rubric_version"],
                criterion_set_version=criteria_version,
                asking_price=r["asking_price"],
                previous_asking_price=r["previous_asking_price"],
                # auction_date 是 DATE，判定要 datetime —— 当天零点即可，
                # 「还剩几天」的粒度本来就是天。
                auction_date=(
                    datetime.combine(auction, datetime.min.time(), tzinfo=UTC) if auction else None
                ),
                reviewed=bool(r["reviewed"]),
            )
        )
        if r["last_notified_at"] is not None:
            states[listing_id] = NotificationState(
                listing_id=listing_id,
                last_notified_at=r["last_notified_at"],
                last_notified_fit=r["last_notified_fit"],
                last_notified_value=r["last_notified_value"],
                last_notified_reason=r["last_notified_reason"],
                last_notified_rubric_version=r["last_notified_rubric_version"],
                last_notified_criterion_set_version=r["last_notified_criterion_set_version"],
            )
        if r["watched"]:
            watched.add(listing_id)
        if r["first_seen"]:
            first_seen.add(listing_id)
    return candidates, states, watched, first_seen


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, default=None, help="写一份 HTML 出来")
    parser.add_argument("--explain", action="store_true", help="列出没通知的房源与原因")
    parser.add_argument(
        "--commit",
        action="store_true",
        help="把这一轮记进 notification_state —— 相当于「已发出」，会启动 7 天安静期",
    )
    args = parser.parse_args(argv)

    now = datetime.now(UTC)
    config = DigestConfig()

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn:
            candidates, states, watched, first_seen = await gather(conn, now)
    finally:
        await pool.close()

    log.info("%d 套已评分的在售房源", len(candidates))
    decided = [(c, decide(c, states.get(c.listing_id), now, config)) for c in candidates]
    digest = build(decided, now, config, watched=watched, first_seen=first_seen)

    if digest.is_empty():
        # 空 digest 不该被发出去 —— 但预览时要说清是为什么空的。
        log.warning("这一轮没有值得通知的房源。用 --explain 看每一套被什么拦住了。")
    else:
        sys.stdout.write(render_text(digest) + "\n")

    if args.explain:
        log.info("——— 没有通知的 %d 套 ———", len(digest.suppressed))
        for listing_id, why in digest.suppressed:
            log.info("  %-16s %s", listing_id, why)

    if args.html:
        args.html.write_text(render_html(digest), encoding="utf-8")
        log.info("HTML 写到 %s", args.html)

    if args.commit:
        await commit(digest)
    elif not digest.is_empty():
        log.info(
            "预览而已，没有写 notification_state（%d 条）。要让 7 天去重开始计时，加 --commit。",
            digest.total(),
        )
    return 0


COMMIT_SQL = """
INSERT INTO notification_state
    (listing_id, last_notified_at, last_notified_fit, last_notified_value,
     last_notified_reason, last_notified_rubric_version, last_notified_criterion_set_version)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (listing_id) DO UPDATE
   SET last_notified_at = EXCLUDED.last_notified_at,
       last_notified_fit = EXCLUDED.last_notified_fit,
       last_notified_value = EXCLUDED.last_notified_value,
       last_notified_reason = EXCLUDED.last_notified_reason,
       last_notified_rubric_version = EXCLUDED.last_notified_rubric_version,
       last_notified_criterion_set_version = EXCLUDED.last_notified_criterion_set_version
"""


async def commit(digest: Digest) -> None:
    """把这一轮记进 `notification_state`。

    ## 为什么这件事需要一个显式开关

    `decide()` 的三条判据（安静期、分数提高 +10、上次通知后降价）全部读这张表。
    **没人写它，那些判据就永远读到 None** —— 每一轮都判「第一次越线」，于是同一套
    房子天天出现，而系统看起来完全正常。实测：这张表现在 0 行，也就是说去重逻辑
    从来没有真正生效过。

    但反过来，让**预览**自动写它更糟：预览一次就消耗掉 7 天安静期，那套房子在真正
    发信的那天会被自己的预览挡住。所以是 `--commit`，且默认关。

    真正的投递（ACS）落地后，它调的就是这个函数 —— 而不是自己再写一遍 upsert。
    `states_after` 的判断（只记进了邮件的、长尾也算、两个版本号都钉住）在那时同样成立。
    """
    states = states_after(digest)
    if not states:
        log.info("没有要记的 —— digest 是空的")
        return

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn, conn.transaction():
            for state in states:
                await conn.execute(
                    COMMIT_SQL,
                    state.listing_id,
                    state.last_notified_at,
                    state.last_notified_fit,
                    state.last_notified_value,
                    state.last_notified_reason,
                    state.last_notified_rubric_version,
                    state.last_notified_criterion_set_version,
                )
    finally:
        await pool.close()

    log.info("已记 %d 条 notification_state —— 这些房源进入 7 天安静期", len(states))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
