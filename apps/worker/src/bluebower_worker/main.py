"""worker 入口。

**统一执行路径**（§8.2）：定时触发（CronJob）和前端「立即运行」按钮都只往
同一个队列发消息，worker 是唯一执行入口。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import asyncpg
from anthropic import AsyncAnthropic
from bluebower_collector import ZoneIndex
from bluebower_contracts import Ablation
from bluebower_curator import build_research_tools
from bluebower_memory import (
    DB_PUBSUB,
    PostgresQueue,
    Repo,
    build_queue,
    create_pool,
    create_redis,
)
from bluebower_telemetry import InstrumentedAnthropic, init_tracing

from .runner import Orchestrator
from .settings import WorkerSettings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s — %(message)s",
)
log = logging.getLogger("bluebower.worker")


async def run(variant: str | None = None) -> int:
    settings = WorkerSettings()
    # 臂名解析放在最前：`no_feedback_history` 会在这里直接报错，
    # 而不是跑完一整轮之后才发现它与 baseline 无差别（见 contracts/ablation.py）。
    ablation = Ablation.from_variant(variant)
    if ablation.variant is not ablation.variant.BASELINE:
        log.warning("消融臂 %s —— 这一轮的行为与生产不同", ablation.variant.value)

    pool = await create_pool(settings.database_url)
    # REDIS_URL 为空 = 开发期无 Redis：checkpointer 退化为进程内（见 checkpointer.py），
    # span processor 跳过进度流 publish。span 仍然写 Postgres，所以成本核算与
    # §3.6 预算熔断不受影响 —— 丢的只有 §9 的那一行实时状态流。
    redis = create_redis(settings.redis_url, db=DB_PUBSUB) if settings.redis_url else None

    span_processor = await init_tracing(
        pool,
        redis,
        service_name="bluebower-worker",
        otlp_endpoint=settings.otel_exporter_otlp_endpoint or None,
    )

    repo = Repo(pool)
    queue = build_queue(
        pool,
        settings.service_bus_connection_string or None,
        settings.service_bus_queue_name,
    )
    if isinstance(queue, PostgresQueue):
        await queue.setup()

    client = InstrumentedAnthropic(AsyncAnthropic(api_key=settings.anthropic_api_key or None))

    # 启动期一次性加载：读 2.3MB GeoJSON 约 42ms，且此刻事件循环里没有别的任务
    # 在等 —— 为它引入 anyio.Path 只会让「这是同步 IO」这件事变得不明显。
    zones = None
    zones_zip = Path(settings.school_zones_zip)
    if zones_zip.exists():  # noqa: ASYNC240
        zones = ZoneIndex.from_zip(zones_zip)
        log.info("学区索引已加载：%d 个学区（%s）", len(zones), zones_zip)
    else:
        log.info("未找到 %s —— within_zone 准则将记为 UNKNOWN", zones_zip)

    orchestrator = Orchestrator(
        repo=repo,
        queue=queue,
        client=client,
        tools=build_research_tools(repo),
        span_processor=span_processor,
        budget_cap_usd=settings.run_budget_cap_usd,
        redis_url=settings.redis_url,
        checkpoint_ttl_hours=settings.checkpoint_ttl_hours,
        zones=zones,
        routes_api_key=settings.google_routes_api_key,
        daily_cap_usd=settings.user_daily_cap_usd,
        backfill_limit=settings.backfill_limit,
        ablation=ablation,
    )

    try:
        users = await _users_with_work(pool)
        if not users:
            log.info("没有待处理的用户 —— 没有人收藏过任何房源，或收藏的都已评过分")
        total = 0
        for user_id in users:
            # **一轮 run 属于一个人。** 偏好、准则、分数、配额全按他算 ——
            # 一个 Orchestrator 实例只服务一个用户，这个不变式让 runner 里的
            # 每一处 `self._repo` 都自动带上正确的归属。
            report = await orchestrator.for_user(repo.for_user(user_id)).run_once()
            total += report.terminal_total()
            log.info(
                "user %s: %s（当日累计 $%.4f）",
                user_id[:8],
                report,
                report.user_spend_today_usd,
            )
    finally:
        span_processor.shutdown()
        if redis is not None:
            await redis.aclose()
        await pool.close()

    log.info("terminal states total=%d (assertable, §3.1.3)", total)
    return 0


async def _users_with_work(pool: asyncpg.Pool) -> list[str]:
    """有待处理工作的用户。

    两个来源，对应两种触发：**队列**是"有人明确要这一条"，**收藏**是失效查询的
    候选池。收藏了但没有任何东西过期的用户也会被列进来 —— 为他跑一次失效查询是
    一条 SQL，比维护一张"谁需要跑"的状态表便宜得多，也不会漏。
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT DISTINCT user_id FROM work_queue
            UNION
            SELECT DISTINCT user_id FROM favorite WHERE status = 'active'
            """
        )
    return [r["user_id"] for r in rows]


def cli() -> None:
    parser = argparse.ArgumentParser(prog="bluebower-worker")
    parser.add_argument(
        "--variant",
        default=None,
        help="消融臂：no_market_baseline | fixed_depth（默认 baseline，即完整流水线）",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.variant)))


if __name__ == "__main__":
    cli()
