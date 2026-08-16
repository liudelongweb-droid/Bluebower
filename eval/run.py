"""度量一次：读标注 + 读库里的分数 → 算指标 → 落 `eval_run`。§7。

    uv run python -m eval.run
    uv run python -m eval.run --subset smoke
    uv run python -m eval.run --kind ablation --variant no_market_baseline

⚠️ **`--variant` 只是给这次度量打标签，它不会改变流水线的行为。** 真正的消融
（关掉市场基线、关掉历史反馈检索、把 Research 换成固定深度）需要 orchestrator
上对应的开关，那些开关还不存在。在它们到位之前，正确的用法是：手工改配置跑一次
worker，再带着 `--variant` 跑一次本命令。把这件事写在这里，是因为一个能接受
`--variant` 却什么都不做的参数，会让消融表上出现看起来像实验结果的数字。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from bluebower_memory import Repo, create_pool

from .harness import compute_metrics, fetch_scores, write_run
from .labels import load_from_db, load_golden

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("eval")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="eval.run", description=__doc__)
    parser.add_argument("--subset", default=None, help="smoke / full；默认全部")
    parser.add_argument("--kind", default="golden", help="golden / ablation")
    parser.add_argument("--variant", default=None, help="消融变体名；见模块 docstring 的警告")
    parser.add_argument(
        "--golden",
        type=Path,
        default=None,
        help="改从一份 TOML 快照读，而不是从 listing_label。默认走数据库。",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="算完打印，不落库。改指标定义时用这个先看一眼。",
    )
    return parser.parse_args(argv)


async def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    pool = await create_pool(os.environ["DATABASE_URL"])
    try:
        repo = Repo(pool)
        rubric = await repo.current_rubric()
        criteria = await repo.current_criteria()

        async with pool.acquire() as conn:
            # 默认从库里读 —— 标签是在卡片上标的，`listing_label` 是真相。
            # TOML 是它的 git 快照，`--golden` 走那条路（离线、可评审）。
            golden = (load_golden(args.golden) if args.golden else await load_from_db(conn)).subset(
                args.subset
            )

            with_fit = golden.with_fit()
            if not with_fit:
                # 空 golden set 不是「跑成功了、指标是 0」，是「还没标注」。
                # 落一个全 0 的 eval_run 会在曲线上留下一个假的起点。
                log.error(
                    "%s 里没有标了 fit 的条目（subset=%s）。到看板上给房源打 1–10 分，"
                    "或用 --golden 指定一份 TOML 快照。",
                    golden.source,
                    args.subset or "all",
                )
                return 2
            log.info(
                "golden set（%s）：%d 条标了 fit，%d 条录了成交价，共 %d 条",
                golden.source,
                len(with_fit),
                len(golden.with_sold_price()),
                len(golden.labels),
            )

            scored = await fetch_scores(conn, [label.listing_id for label in golden.labels])
            metrics = compute_metrics(golden, scored)

            log.info("——— 指标 ———")
            for metric in metrics:
                shown = "—（算不出来）" if metric.value is None else f"{metric.value:.4f}"
                gate = "" if metric.gated else "   [不设门禁]"
                log.info("  %-24s %s%s", metric.name, shown, gate)
                if metric.detail:
                    log.info("      %s", metric.detail)

            if args.dry_run:
                log.info("--dry-run：不落库")
                return 0

            run_id = await write_run(
                conn,
                metrics,
                kind=args.kind,
                subset=args.subset,
                rubric_version=rubric.version_hash,
                criterion_set_version=criteria.version if criteria else None,
                variant=args.variant,
            )
        log.info(
            "写入 eval_run id=%s（kind=%s subset=%s rubric=%s criteria=v%s）",
            run_id,
            args.kind,
            args.subset or "all",
            rubric.version_hash,
            criteria.version if criteria else "—",
        )
    finally:
        await pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
