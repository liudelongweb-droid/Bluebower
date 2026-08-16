"""回归门禁 —— **Prompt CI 的全部意义**。design.md §7 必做项。

    uv run python -m eval.gate --subset smoke --max-regression 0.05

拿最近一次 `eval_run` 与它之前那一次同类的比，任何一个受管指标掉超过阈值就
`exit 1`。没有这一步，golden set 只是一堆存进数据库的数字，改 prompt 时没有
任何东西会拦住你。

## 三条不显然的规则

**只比同一个 (kind, subset, variant)。** smoke 的 10 条与 full 的全量算出来的
precision 不可比；把它们串成一条曲线，PR 与 merge 的交替会看起来像剧烈的
质量波动。

**退化的指标不设门禁。** `precision_at_10` 在样本不足时不看排序（见
`metrics` 模块），对它设阈值拦不住任何回归，只会在样本数变动时随机地红 ——
而一个随机地红的门禁，一个月内就会被所有人加上 `--no-verify` 的心态绕过。
是否受管由写入方标在 `detail.gated` 上。

**指标消失也算回归。** 上一次有 `spearman_fit` 而这次没有，意味着它从
「算得出」变成了「算不出」—— 通常是覆盖率塌了或标签一侧失去方差。那是一次
实实在在的退步，而只比较两边都存在的指标会把它当成无事发生。

## rubric / criteria 变了怎么办

**不自动放行。** 换 rubric 或改准则确实会让分数整体平移，此时红是预期的 ——
但把它变成自动豁免，等于让「改 prompt」成为绕过门禁的方法。这里的做法是照常
失败，并在输出里明确指出两次运行的版本不同，由人来决定这次下降是否可接受。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from typing import Any

from bluebower_memory import create_pool

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("eval.gate")

EXIT_OK, EXIT_REGRESSED, EXIT_NO_BASELINE = 0, 1, 0
"""**没有基线时 exit 0。** 第一次跑 golden set 必然没有可比对象，此时失败会让
门禁在引入的第一天就挡住所有 PR，而它什么都没证明。这与「指标消失算回归」
不矛盾：那一条比的是两次都存在的运行。"""


async def _fetch_runs(conn: Any, kind: str, subset: str | None, variant: str | None) -> list[Any]:
    return await conn.fetch(
        """
        SELECT id, started_at, rubric_version, criterion_set_version, git_sha
        FROM eval_run
        WHERE kind = $1
          AND subset IS NOT DISTINCT FROM $2
          AND variant IS NOT DISTINCT FROM $3
        ORDER BY started_at DESC
        LIMIT 2
        """,
        kind,
        subset,
        variant,
    )


async def _fetch_metrics(conn: Any, run_id: int) -> dict[str, tuple[float, bool]]:
    """`name -> (value, gated)`。`gated` 缺失时按**不受管**处理 —— 旧行没有这个
    键，而把它们默认成受管会让门禁去卡一批当时根本没打算卡的指标。"""
    rows = await conn.fetch(
        "SELECT name, value, detail FROM eval_metric WHERE eval_run_id = $1", run_id
    )
    return {
        r["name"]: (float(r["value"]), bool((r["detail"] or {}).get("gated", False))) for r in rows
    }


def compare(
    current: dict[str, tuple[float, bool]],
    baseline: dict[str, tuple[float, bool]],
    max_regression: float,
) -> list[str]:
    """返回失败原因列表。空列表 = 通过。**纯函数**，可直接单测。"""
    failures: list[str] = []
    for name, (before, gated) in sorted(baseline.items()):
        if not gated:
            continue
        if name not in current:
            failures.append(
                f"{name}: was {before:.4f}, now missing — it stopped being computable, "
                f"which is a regression even though there is no number to compare"
            )
            continue
        now, _ = current[name]
        drop = before - now
        if drop > max_regression:
            failures.append(f"{name}: {before:.4f} -> {now:.4f} (down {drop:.4f})")
    return failures


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.gate", description=__doc__)
    parser.add_argument("--subset", default=None)
    parser.add_argument("--kind", default="golden")
    parser.add_argument("--variant", default=None)
    parser.add_argument("--max-regression", type=float, default=0.05)
    args = parser.parse_args(argv)

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        async with pool.acquire() as conn:
            runs = await _fetch_runs(conn, args.kind, args.subset, args.variant)
            if len(runs) < 2:
                log.info(
                    "只有 %d 次 %s/%s 运行 —— 没有基线可比，放行。",
                    len(runs),
                    args.kind,
                    args.subset or "all",
                )
                return EXIT_NO_BASELINE

            head, base = runs[0], runs[1]
            current = await _fetch_metrics(conn, head["id"])
            previous = await _fetch_metrics(conn, base["id"])
    finally:
        await pool.close()

    log.info(
        "对比 run %s（%s）← run %s（%s）", head["id"], head["git_sha"], base["id"], base["git_sha"]
    )
    if (head["rubric_version"], head["criterion_set_version"]) != (
        base["rubric_version"],
        base["criterion_set_version"],
    ):
        # 不豁免，只告知 —— 让人知道下面的下降可能有正当理由，但仍要有人拍板。
        log.warning(
            "⚠️ 两次运行的评分定义不同（rubric %s → %s，criteria v%s → v%s）。"
            "指标平移是预期的，但门禁不会因此放行。",
            base["rubric_version"],
            head["rubric_version"],
            base["criterion_set_version"],
            head["criterion_set_version"],
        )

    failures = compare(current, previous, args.max_regression)
    if not failures:
        log.info("通过：受管指标没有下降超过 %.4f", args.max_regression)
        return EXIT_OK

    log.error("回归 %d 项（阈值 %.4f）：", len(failures), args.max_regression)
    for line in failures:
        log.error("  %s", line)
    return EXIT_REGRESSED


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
