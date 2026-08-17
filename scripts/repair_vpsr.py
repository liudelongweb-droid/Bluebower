"""维州政府数据格式漂移时，跑一次 schema 自愈。design.md §3.2。

    uv run python scripts/repair_vpsr.py --golden                    # 用内置漂移快照演示
    uv run python scripts/repair_vpsr.py data/vpsr/median-house-q1-2026.xls
    uv run python scripts/repair_vpsr.py <file> --property-type unit

## 它做什么、不做什么

**做**：用当前策略解析一次；解析得动就直接退出（没有要修的东西）；解析不动就把
文件结构和失败原因递给修复 agent，让它在沙箱里试，最后把通过全部 golden fixture
的那一版**写成一个 .py 提案文件**。

**不做**：不改 `vic_sales.py`，不写数据库，不开 PR。§3.2 的护栏是「改代码只能开
PR」，而这个脚本连 PR 都不开 —— 它把补丁放在你面前，你看过之后自己决定。这不是
偷懒：一个能自动合并自己所写解析器的系统，在数据源那天只是多了一行空表头时，会
安静地把一整个季度的中位价解析成零。

## 花钱

一次循环最多 8 次工具调用，路由是 Sonnet 5（`ROUTES["acquisition_repair"]`）。
`DATABASE_URL` 可用时 span 会落库，于是这次花了多少钱在成本视图里查得到；不可用
时照常跑，只是没有成本记录。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from anthropic import AsyncAnthropic
from bluebower_collector import DriftSample, drift_sample, repair_vpsr, sample_from_file
from bluebower_contracts import PropertyType, SchemaRepairProposal
from bluebower_memory import create_pool
from bluebower_telemetry import InstrumentedAnthropic, traced

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("repair")

DEFAULT_OUT = Path("var/repair-proposals")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, help="要解析的 VPSR 文件（.xls/.xlsx）")
    parser.add_argument(
        "--golden",
        action="store_true",
        help="不读文件，改用内置的漂移快照 —— 没有真实新文件时用它演示",
    )
    parser.add_argument("--property-type", default="house", choices=[t.value for t in PropertyType])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="提案写到哪个目录")
    return parser.parse_args()


@asynccontextmanager
async def _traced(service_name: str) -> AsyncGenerator[None]:
    """有 Postgres 就把 span 落库，没有就算了。

    成本核算是好事，但不该成为「数据源格式变了要不要修」的前置条件。

    ⚠️ 用 `telemetry.traced` 而不是自己 `init_tracing` + `shutdown()`：
    `shutdown()` 只取消 drain 任务，队列里没写完的 span 会被丢掉 —— 第一次真跑
    这个脚本时就是这样，8 次工具调用花的钱一条都没落库。
    """
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        yield
        return
    try:
        pool = await create_pool(url)
    except Exception as exc:  # 落不了 span 不该让修复跑不起来
        log.warning("span 未落库（%s）—— 这次修复的成本不会被记账", exc)
        yield
        return
    try:
        async with traced(pool, service_name=service_name):
            yield
    finally:
        await pool.close()


def write_proposal(proposal: SchemaRepairProposal, out_dir: Path, sample_name: str) -> Path:
    """提案落成一个 .py 文件。**不是**一个补丁，也不覆盖任何现有文件。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{stamp}-{proposal.source}-strategy.py"

    verdicts = "\n".join(
        f"#   {'PASS' if v.passed else 'FAIL'}  {v.fixture}"
        + (f" — {'; '.join(v.violations)}" if v.violations else "")
        for v in proposal.verification
    )
    header = f"""# schema 自愈提案 —— {sample_name}
# 生成于 {stamp}，工具调用 {proposal.tool_calls} 次，accepted={proposal.accepted}
#
# 模型的说明：
# {proposal.summary or "(无)"}
#
# 验证结果：
{verdicts or "#   (无)"}
#
# ⚠️ 这是提案，不是修复。要落地：把下面两个函数搬进
#    packages/collector/src/bluebower_collector/vic_sales.py 的对应位置，
#    把漂移样本加进 golden/ 与 GOLDEN_NAMES，然后开 PR。
"""
    path.write_text(header + "\n\n" + proposal.strategy_code + "\n", encoding="utf-8")
    return path


async def main() -> int:
    args = parse_args()
    property_type = PropertyType(args.property_type)

    if args.golden:
        sample: DriftSample = drift_sample()
    elif args.path is not None:
        if not args.path.exists():
            log.error("文件不存在：%s", args.path)
            return 2
        sample = sample_from_file(args.path, property_type=property_type)
    else:
        log.error("要么给一个文件路径，要么加 --golden")
        return 2

    if not sample.violations:
        log.info("%s 用当前策略解析正常 —— 没有要修的东西", sample.name)
        return 0

    log.info("%s 解析失败：", sample.name)
    for violation in sample.violations:
        log.info("  · %s", violation)

    async with _traced("bluebower-repair"):
        client = InstrumentedAnthropic(AsyncAnthropic())
        proposal = await repair_vpsr(client=client, sample=sample)

    for verdict in proposal.verification:
        log.info(
            "  %s  %s%s",
            "PASS" if verdict.passed else "FAIL",
            verdict.fixture,
            f" — {'; '.join(verdict.violations)}" if verdict.violations else "",
        )

    if not proposal.accepted:
        log.error("没有拿到可用补丁：%s（工具调用 %d 次）", proposal.failure, proposal.tool_calls)
        if proposal.strategy_code:
            path = write_proposal(proposal, args.out, sample.name)
            log.info("最后一次未通过的尝试写在 %s —— 留着是为了能看出它差在哪", path)
        return 1

    path = write_proposal(proposal, args.out, sample.name)
    log.info("提案已写入 %s（工具调用 %d 次）", path, proposal.tool_calls)
    log.info("下一步是人做的：读一遍代码 → 搬进 vic_sales.py → 把漂移样本加进 golden → 开 PR")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
