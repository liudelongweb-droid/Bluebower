"""把 `listing_label` 导出成 git 里可 diff 的 TOML 快照。

    uv run python scripts/export_golden_set.py            # 打印
    uv run python scripts/export_golden_set.py --write    # 写 eval/golden/valuation.toml

## 这是导出，不是模板

标注发生在看板的卡片上（`ListingReview`），**真相在数据库里**。这个脚本只做
一件事：把它落成一份文本，让标签能进 git、能在 PR 里被看见、能在一次误删之后
恢复。`eval.run --golden <file>` 可以反过来从快照读。

上一版这里是个「生成待填模板」的脚本，那个形状注定没人会用：标注和看房源是
两件分开的事，于是标注永远排在别的事后面。

## 两轴的形状不同

    fit         1–10 主观评分    只有你知道「多符合我的偏好」
    sold_price  真实成交价       市场裁决「这个价合不合理」

value 轴刻意不是评分 —— 理由见 `packages/contracts/evaluation.py` 的模块 docstring。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

from bluebower_memory import create_pool

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("golden")

TARGET = Path(__file__).parent.parent / "eval" / "golden" / "valuation.toml"

SMOKE_SIZE = 10
"""PR 上跑的子集大小（§7 Prompt CI 分层）。按 listing_id 稳定排序取前 N ——
用随机会让每次导出换一批，而 smoke 与 full 的曲线各自需要连续性。"""

HEADER = """# BlueBower golden set —— `listing_label` 的快照。**不要手改这个文件。**
#
# 标注在看板的卡片上做（Listings → 展开一条 → Your verdict），真相在数据库里。
# 这份文本只为让标签能进 git、能在 PR 里被看见、能在误删之后恢复。
# 重新导出：uv run python scripts/export_golden_set.py --write
#
# 两轴的形状不同，这不是不对称：
#
#   fit         1–10 主观评分  只有你知道「多符合我的偏好」（0 = 还没标）
#   sold_price  真实成交价     市场裁决「这个价合不合理」（缺省 = 还没卖/没录）
#
# fit 的锚点在偶数档，奇数档是「介于两者之间」：
#
#   10 一定去看    8 想去看    6 会看一眼    4 大概不看    2 绝不看
#
# ≥8 算「相关」（FIT_RELEVANT）—— precision@k 的分子数的就是它。
#
# 让人凭感觉给价格打 1–10 是把它当成偏好，而它不是；让模型打分更糟 ——
# value_score 本来就是模型产出的，标签也归模型的话，指标测的是模型与自己一致。
#
subsets = ["smoke", "full"]
"""


def render(entries: list[dict[str, Any]]) -> str:
    lines = [HEADER]
    for entry in entries:
        lines.append("\n[[listing]]")
        lines.append(f'listing_id = "{entry["listing_id"]}"')
        lines.append(f'address    = "{entry["address"]}"')
        lines.append(f'subset     = "{entry["subset"]}"')
        lines.append(f"fit        = {entry['fit'] or 0}")
        if entry["sold_price"]:
            lines.append(f"sold_price = {entry['sold_price']}")
        note = (entry.get("note") or "").replace('"', "'")
        if note:
            lines.append(f'note       = "{note}"')
    return "\n".join(lines) + "\n"


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help=f"写入 {TARGET}")
    args = parser.parse_args(argv)

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT lab.listing_id, l.address, lab.fit, lab.sold_price, lab.note
                FROM listing_label lab
                JOIN listing l ON l.id = lab.listing_id
                ORDER BY lab.listing_id
                """
            )
    finally:
        await pool.close()

    if not rows:
        log.warning(
            "`listing_label` 是空的 —— 还没有标过任何房源。"
            "到看板上展开一条房源，在 Your verdict 里打 1–10 分。"
        )
        return 1

    entries = [
        {
            "listing_id": r["listing_id"],
            "address": r["address"],
            "subset": "smoke" if i < SMOKE_SIZE else "full",
            "fit": r["fit"],
            "sold_price": r["sold_price"],
            "note": r["note"],
        }
        for i, r in enumerate(rows)
    ]

    text = render(entries)
    if not args.write:
        sys.stdout.write(text)
        log.info("以上是快照（未写盘）。加 --write 落到 %s", TARGET)
        return 0

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(text, encoding="utf-8")
    log.info(
        "写入 %s：%d 条（%d 条标了 fit，%d 条录了成交价）",
        TARGET,
        len(entries),
        sum(1 for e in entries if e["fit"]),
        sum(1 for e in entries if e["sold_price"]),
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
