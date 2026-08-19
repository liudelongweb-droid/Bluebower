"""度量一次：读标注 + 读库里的分数 → 算指标 → 落 `eval_run`。§7。

    uv run python -m eval.run
    uv run python -m eval.run --subset smoke
    uv run python -m eval.run --kind ablation --variant no_market_baseline

## `--variant` 在这里仍然只是标签 —— 改行为的开关在 worker 上

一次消融是**两条命令**，顺序不能反：

    uv run bluebower-worker --once --variant no_market_baseline   # ① 用那一臂的行为跑一遍
    uv run python -m eval.run --kind ablation --variant no_market_baseline   # ② 度量它

① 才是改行为的地方（`bluebower_contracts.Ablation` → `Orchestrator` → 图），
② 只是把指标按臂名分组存下来。两条命令的 `--variant` 必须写同一个名字 ——
写错的后果是表里那一行的标签与它实际跑的东西不一致，而这是这张表唯一不能出错
的地方（所以 ① 对未知臂名直接报错，不会静默回落到 baseline）。

⚠️ `no_feedback_history` 那一臂 ① 会拒绝执行：§5.6 的检索还没实现，它与 baseline
完全相同，跑它只会在表里留下一对看起来像实验结果的相同数字。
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
