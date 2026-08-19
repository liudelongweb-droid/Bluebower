"""Cost Agent 的调用方 —— 读 trace，提降本方案。design.md §3.6。

    uv run python scripts/cost_review.py                 # 最近 30 天
    uv run python scripts/cost_review.py --days 7
    uv run python scripts/cost_review.py --run-id run_20260817T... --dry

## 熔断是代码，这个脚本不是熔断

预算熔断在 `Orchestrator.run_once` 里，是一行 `if spent >= cap`，跑在控制路径上。
这个脚本是**离线**的：它不参与任何一次运行的决策，产出是一份给人看的提案。
§3.6 那句「执行用确定性代码，优化用 agent」说的就是这条界线。

## 提案落地的唯一方式是改 `pricing.py` 的 ROUTES，走 PR

脚本不写路由表。一个能自己改模型路由的 agent，在某次采样恰好显示 Haiku 够用时，
会把 Valuation 降级，而看板上不会有任何东西提示分数的来源变了。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from anthropic import AsyncAnthropic
from bluebower_contracts import CostReview
from bluebower_memory import create_pool
from bluebower_telemetry import (
    InstrumentedAnthropic,
    NodeCost,
    aggregate_spans,
    review_cost,
    traced,
    waste_signals,
)

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("cost")

DEFAULT_OUT = Path("var/cost-reviews")

SPANS_SQL = """
SELECT name, status, latency_ms, attributes
FROM trace_span
WHERE started_at >= now() - $1::interval
  AND ($2::text IS NULL OR run_id = $2)
  -- 只要真正调过模型的 span。节点 span（divergence / persist）没有成本属性，
  -- 混进来会把「平均每次调用多少钱」的分母稀释掉。
  AND attributes ? 'bluebower.cost.usd'
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--run-id", default=None, help="只看某一次运行")
    parser.add_argument("--dry", action="store_true", help="只打聚合与确定性信号，不调模型")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser.parse_args()


def print_table(nodes: list[NodeCost]) -> None:
    total = sum(n.cost_usd for n in nodes)
    log.info("%-26s %6s %10s %10s %9s %8s", "node", "calls", "cost $", "avg $", "cache", "retries")
    for node in nodes:
        log.info(
            "%-26s %6d %10.5f %10.5f %8.1f%% %8d",
            node.node,
            node.calls,
            node.cost_usd,
            node.avg_cost_usd,
            node.cache_hit_ratio * 100,
            node.retries,
        )
    log.info("%-26s %6d %10.5f", "TOTAL", sum(n.calls for n in nodes), total)


def write_review(review: CostReview, out_dir: Path, header: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{stamp}-cost.md"
    lines = [f"# Cost review — {header}", ""]
    if review.note:
        lines += [review.note, ""]
    lines += ["## Findings", ""]
    lines += [f"- **{f.node}** — {f.observation}  \n  _{f.evidence}_" for f in review.findings] or [
        "_(none)_"
    ]
    lines += ["", "## Proposals", ""]
    for p in review.proposals:
        # 0 是「没有足够材料估算」，不是「省不了」—— 模型被要求不要编数字，
        # 那条要求的代价就是这里常常拿到 0。渲染成「~0% saving」会把一条
        # 「值得试但没法预估」的建议读成「试了也没用」。
        saving = (
            f"~{p.expected_saving_pct:.0f}% saving" if p.expected_saving_pct else "saving not sized"
        )
        lines += [
            f"### {p.node} · {p.lever} · {saving}",
            "",
            p.change,
            "",
            f"- **Risk:** {p.quality_risk}",
            f"- **Verify:** {p.verification}",
            "",
        ]
    if not review.proposals:
        lines += ["_(none)_", ""]
    lines += ["> 提案而已。落地方式是改 `pricing.py` 的 ROUTES，走 PR。"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def main() -> int:
    args = parse_args()
    window = timedelta(days=args.days)

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn:
            rows = await conn.fetch(SPANS_SQL, window, args.run_id)
    finally:
        await pool.close()

    if not rows:
        log.info(
            "最近 %d 天没有带成本的 span —— 先跑一次 `uv run bluebower-worker --once`", args.days
        )
        return 0

    nodes = aggregate_spans([dict(r) for r in rows])
    print_table(nodes)
    for signal in waste_signals(nodes):
        log.info("  · %s", signal)

    if args.dry:
        log.info("--dry：不调用模型")
        return 0

    # 这个 agent 自己的花费也要进同一张表 —— §6.1 说 trace 同时承担计量，
    # 而一个「分析成本」的 agent 不记自己的成本，正好是那句话最可笑的反例。
    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with traced(pool, service_name="bluebower-cost-review"):
            client = InstrumentedAnthropic(AsyncAnthropic())
            review = await review_cost(nodes, client=client)
    finally:
        await pool.close()
    if review.note:
        log.info("%s", review.note)
    for proposal in review.proposals:
        log.info(
            "提案 %s / %s（%s）：%s",
            proposal.node,
            proposal.lever,
            f"约省 {proposal.expected_saving_pct:.0f}%"
            if proposal.expected_saving_pct
            else "省多少没估出来",
            proposal.change,
        )
        log.info("    风险：%s", proposal.quality_risk)

    path = write_review(review, args.out, f"last {args.days}d, {len(rows)} model calls")
    log.info("写入 %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
