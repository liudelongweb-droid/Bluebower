"""Quality Agent 的调用方 —— 拿两次 eval 的差，问「为什么」。design.md §3.5。

    uv run python scripts/quality_review.py                  # 最近两次 golden 运行
    uv run python scripts/quality_review.py --subset smoke
    uv run python scripts/quality_review.py --dry            # 只打材料，不调模型

## 它与 `eval.gate` 的分工

`gate` 回答「能不能合」—— 一个布尔值，跑在 CI 上，必须便宜且不带判断。
这个脚本回答「为什么动了」—— 花钱、要人读、产出的是一个提案。**两者都需要**：
只有门禁没有诊断，红了之后只能靠猜；只有诊断没有门禁，谁都可以合。

## ⚠️ 现在它多半会说「数据不够」

golden set 只有 4 条，而 `curator.quality` 在样本 < 10 时**根本不调模型**
（`MIN_SAMPLE`）。那是刻意的：四个点上的秩相关，挪动一条房源就能从 −0.95 翻到
+0.4，让模型去解释它一定能编出一段听起来很有道理的因果。数据够了再回来。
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

from anthropic import AsyncAnthropic
from bluebower_contracts import QualityReview
from bluebower_curator import ReviewInput, metric_deltas, review_quality
from bluebower_memory import create_pool
from bluebower_telemetry import InstrumentedAnthropic, traced

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("quality")

DEFAULT_OUT = Path("var/quality-reviews")

LOWER_IS_BETTER: set[str] = set()
"""本系统当前记录的指标（spearman_*、precision_at_*、coverage_*）**全部是越大越好**。

这个空集合是给未来的：加一条 `avg_cost_usd` 或 `p95_latency_ms` 之后，忘了把它
写进来的后果是一次成本下降被报成回归 —— 而那种报告会让人开始忽略这个 agent。
"""

RUNS_SQL = """
SELECT id, started_at, rubric_version, criterion_set_version, git_sha
FROM eval_run
WHERE kind = $1
  AND subset IS NOT DISTINCT FROM $2
  AND variant IS NOT DISTINCT FROM $3
ORDER BY started_at DESC
LIMIT 2
"""

MOVERS_SQL = """
SELECT l.address, v.fit_score, lab.fit AS label_fit, v.value_score, lab.sold_price
FROM listing_label lab
JOIN listing l ON l.id = lab.listing_id
JOIN listing_valuation v ON v.listing_id = lab.listing_id
WHERE lab.fit IS NOT NULL
ORDER BY abs(v.fit_score / 10.0 - lab.fit) DESC
LIMIT 5
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", default="golden")
    parser.add_argument("--subset", default=None)
    parser.add_argument("--variant", default=None)
    parser.add_argument("--dry", action="store_true", help="只打印材料，不调用模型")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser.parse_args()


async def _metrics(conn: Any, run_id: int) -> dict[str, float]:
    rows = await conn.fetch("SELECT name, value FROM eval_metric WHERE eval_run_id = $1", run_id)
    return {r["name"]: float(r["value"]) for r in rows}


def _changed(newer: Any, older: Any) -> list[str]:
    """两次运行之间变过的东西 —— 根因诊断唯一的因果线索。"""
    out: list[str] = []
    for field, label in (
        ("rubric_version", "valuation rubric"),
        ("criterion_set_version", "criterion set"),
        ("git_sha", "code"),
    ):
        before, after = older[field], newer[field]
        if before != after:
            out.append(f"{label}: {before} → {after}")
    return out or ["nothing recorded as changed between the two runs"]


def write_review(review: QualityReview, out_dir: Path, header: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{stamp}-quality.md"
    body = [
        f"# Quality review — {header}",
        "",
        f"**Verdict:** {review.verdict} · **cause:** {review.suspected_cause} "
        f"· **confidence:** {review.confidence}",
        "",
        review.diagnosis,
        "",
        "## Evidence",
        *[f"- {e}" for e in review.evidence],
        "",
        "## Proposed change",
        review.proposed_change or "_(none — see the diagnosis for what would settle it)_",
        "",
        "> 提案而已。§3.5 的护栏是「只能开 PR，绝不自动改生产 prompt」。",
    ]
    path.write_text("\n".join(body) + "\n", encoding="utf-8")
    return path


async def main() -> int:
    args = parse_args()
    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn:
            runs = await conn.fetch(RUNS_SQL, args.kind, args.subset, args.variant)
            if len(runs) < 2:
                # 与 gate 同一个判断：第一次跑必然没有可比对象，那不是失败
                log.info(
                    "只有 %d 次 %s 运行 —— 没有可比对象。先跑一次 `python -m eval.run`。",
                    len(runs),
                    args.kind,
                )
                return 0
            newer, older = runs[0], runs[1]
            before, after = await _metrics(conn, older["id"]), await _metrics(conn, newer["id"])
            sample_size = await conn.fetchval(
                "SELECT count(*) FROM listing_label WHERE fit IS NOT NULL"
            )
            movers = [
                f"{r['address']}: system fit {r['fit_score']:.1f}/100 vs yours {r['label_fit']}/10"
                for r in await conn.fetch(MOVERS_SQL)
            ]
    finally:
        await pool.close()

    deltas = metric_deltas(
        before,
        after,
        # ⚠️ 括号是必要的：`-` 比 `|` 结合得紧，漏了它就变成
        # `before | (after - LOWER)`，于是 LOWER 里的指标只要出现在上一次运行里
        # 就仍被当成越大越好 —— 一次成本下降会被报成回归。
        higher_is_better=(set(before) | set(after)) - LOWER_IS_BETTER,
    )
    material = ReviewInput(
        deltas=deltas,
        sample_size=int(sample_size or 0),
        before_label=f"run {older['id']} ({older['started_at']:%Y-%m-%d})",
        after_label=f"run {newer['id']} ({newer['started_at']:%Y-%m-%d})",
        movers=movers,
        changed_versions=_changed(newer, older),
    )

    for delta in deltas:
        log.info(
            "  %-22s %8.4f → %8.4f  (%+.4f)%s",
            delta.name,
            delta.before,
            delta.after,
            delta.delta,
            "  ← regressed" if delta.regressed else "",
        )
    log.info(
        "标注房源 %d 条；两次之间变过：%s",
        material.sample_size,
        "; ".join(material.changed_versions),
    )

    if args.dry:
        log.info("--dry：不调用模型")
        return 0

    # 样本足够时这里会真的调模型 —— 那次调用的花费同样要落库（§6.1）。
    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with traced(pool, service_name="bluebower-quality-review"):
            client = InstrumentedAnthropic(AsyncAnthropic())
            review = await review_quality(material, client=client)
    finally:
        await pool.close()
    log.info("verdict=%s cause=%s", review.verdict, review.suspected_cause)
    log.info("%s", review.diagnosis)

    path = write_review(review, args.out, material.after_label)
    log.info("写入 %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
