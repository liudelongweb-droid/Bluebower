"""worker 入口。

**统一执行路径**（§8.2）：定时触发（CronJob）和前端「立即运行」按钮都只往
同一个队列发消息，worker 是唯一执行入口。

**默认常驻消费**，`--once` 才是跑一轮就退出。两者的差别不是风格：§5.2 承诺
「收藏后约 70 秒出结果」，而收藏只是往队列写一行 —— 没有一个一直在听的消费者，
那一行要等到下一次 CronJob 才被看见。k8s 侧本来就按常驻画的（`agent-worker` 是
Deployment 不是 Job，KEDA 按队列深度伸缩），一跑完就退出的进程在那里只会被
反复重启。`--once` 留给临时重跑和 eval：它们要的正是「做完就结束」。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from anthropic import AsyncAnthropic
from bluebower_collector import ZoneIndex
from bluebower_contracts import Ablation, FavoriteStatus
from bluebower_curator import build_research_tools
from bluebower_memory import (
    APP_ROLE,
    DB_PUBSUB,
    PostgresQueue,
    Queue,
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


async def run(variant: str | None = None, *, once: bool = False) -> int:
    settings = WorkerSettings()
    # 臂名解析放在最前：`no_feedback_history` 会在这里直接报错，
    # 而不是跑完一整轮之后才发现它与 baseline 无差别（见 contracts/ablation.py）。
    ablation = Ablation.from_variant(variant)
    if ablation.variant is not ablation.variant.BASELINE:
        log.warning("消融臂 %s —— 这一轮的行为与生产不同", ablation.variant.value)

    pool = await create_pool(settings.database_url)
    await _refuse_restricted_role(pool)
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
        # 学区索引与 geocode key 一路显式传进工具面 —— 缺哪个降级哪个工具，
        # 而不是让采集层自己去读 os.environ（见 settings 里 routes key 那段）。
        tools=build_research_tools(
            repo, zones=zones, geocode_api_key=settings.google_routes_api_key or None
        ),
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
        if once:
            total = await _one_pass(pool, repo, queue, orchestrator)
        else:
            total = await _serve(pool, repo, queue, orchestrator, settings, _stop_event())
    finally:
        span_processor.shutdown()
        if redis is not None:
            await redis.aclose()
        await pool.close()

    log.info("terminal states total=%d (assertable, §3.1.3)", total)
    return 0


async def _refuse_restricted_role(pool: asyncpg.Pool) -> None:
    """worker 必须以 owner 身份连库。连成受限角色的话，**它会安静地什么都不做**。

    worker 的第一步是问「谁有待办」—— 那是一条跨用户的查询，而受限角色
    `bluebower_app`（迁移 0015/0016）在 RLS 下只看得见绑定用户的行，没绑归属就
    一行也没有。于是它每 2 秒查一次、每次都得到空集、日志一片祥和，而队列里的
    活没人干。把 `APP_DATABASE_URL` 误填进 `DATABASE_URL` 就是这个后果。

    宁可起不来：起不来是一条日志，安静地不干活是几个小时之后才发现的。
    """
    async with pool.acquire() as conn:
        role = await conn.fetchval("SELECT current_user")
    if role == APP_ROLE:
        raise RuntimeError(
            f"worker 连到了受限角色 {APP_ROLE} —— 它看不见跨用户的队列与收藏，"
            " 会安静地空转。DATABASE_URL 要给 owner 账号；"
            f" {APP_ROLE} 那条连接串是给 API 的（APP_DATABASE_URL）。"
        )


async def _run_for_user(orchestrator: Orchestrator, repo: Repo, user_id: str) -> int:
    """为一个用户跑一轮，返回进入终态的候选数。

    **一轮 run 属于一个人。** 偏好、准则、分数、配额全按他算 —— 一个 Orchestrator
    实例只服务一个用户，这个不变式让 runner 里的每一处 `self._repo` 都自动带上
    正确的归属。
    """
    report = await orchestrator.for_user(repo.for_user(user_id)).run_once()
    log.info("user %s: %s（当日累计 $%.4f）", user_id[:8], report, report.user_spend_today_usd)
    return report.terminal_total()


# ════════════════════════════════════════════════════ --once：跑一轮就退出
async def _one_pass(
    pool: asyncpg.Pool, repo: Repo, queue: Queue, orchestrator: Orchestrator
) -> int:
    users = await _users_with_work(pool, queue)
    if not users:
        log.info("没有待处理的用户 —— 没有人收藏过任何房源，或收藏的都已评过分")
    total = 0
    for user_id in users:
        total += await _run_for_user(orchestrator, repo, user_id)
    return total


# ════════════════════════════════════════════════════ 默认：常驻消费
async def _serve(
    pool: asyncpg.Pool,
    repo: Repo,
    queue: Queue,
    orchestrator: Orchestrator,
    settings: WorkerSettings,
    stop: asyncio.Event,
) -> int:
    """一直消费，直到收到 SIGINT/SIGTERM。

    **两种触发，两种节奏**（§3.1.4 的两条 lane 在这里显形）：

      增量  队列 —— 每 `poll_interval_seconds` 问一次「有谁有工作」。这是
            「收藏后约 70 秒出结果」里那个「开始」的延迟。
      存量  失效查询 —— 每 `sweep_interval_seconds` 一次。偏好/准则/基线变了才
            需要重评，没有人在等它立刻发生。

    **停止是在两轮之间发生的，不打断进行中的那一轮。** k8s 的
    `terminationGracePeriodSeconds: 60` 短于一轮的典型时长，所以被 SIGKILL 是
    正常路径而不是异常：粗恢复（领域表终态）与细恢复（同 thread_id 续跑 checkpoint）
    本来就是为可突发实例被驱逐设计的，见 workloads.yaml。

    `stop` 由调用方给（生产是信号，测试是显式置位）—— 循环本身不碰信号处理。
    """
    log.info(
        "常驻消费：队列每 %.1fs，失效查询每 %.0fs（--once 回到跑一轮就退出）",
        settings.poll_interval_seconds,
        settings.sweep_interval_seconds,
    )

    total = 0
    next_sweep = 0.0  # 0 = 启动后立刻扫一次，与 --once 的首轮行为一致
    cooling: dict[str, float] = {}
    idle_logged = False

    while not stop.is_set():
        now = time.monotonic()
        # ⚠️ **问队列这一步也会失败。** 实测：笔记本睡了一下，asyncpg 抛
        # `ConnectionDoesNotExistError`（底下是 WinError 121），而这一句当时没有任何
        # 保护 —— 一个本该常驻几天的进程被一次网络抖动杀掉。
        #
        # 「一个用户跑挂了不带走进程」的道理在这里同样成立，而且更硬：连接断开是
        # 长期运行的进程**必然**会遇到的事，不是异常情况。asyncpg 的连接池会在
        # 下一次取用时重建连接，所以退一个轮询周期再试就够。
        try:
            users = await queue.pending_users()
            if now >= next_sweep:
                next_sweep = now + settings.sweep_interval_seconds
                for user_id in await _users_with_favorites(pool):
                    if user_id not in users:
                        users.append(user_id)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            # 不打全栈：连接抖动会连着发生几十次，全栈会把日志淹掉。
            log.warning(
                "查询待办失败，%.1fs 后重试", settings.poll_interval_seconds, exc_info=False
            )
            idle_logged = False
            await _sleep_unless_stopped(stop, settings.poll_interval_seconds)
            continue

        # 退避中的用户跳过 —— 但**不清空他的队列**：等他把偏好设好，那条工作项还在。
        users = [u for u in users if cooling.get(u, 0.0) <= now]

        if not users:
            if not idle_logged:
                log.info("空闲 —— 等待收藏入队")
                idle_logged = True
            await _sleep_unless_stopped(stop, settings.poll_interval_seconds)
            continue
        idle_logged = False

        for user_id in users:
            if stop.is_set():
                break
            async with _user_lock(pool, user_id) as acquired:
                if not acquired:
                    # 另一个副本正在为他跑（KEDA 最多 3 个）。跳过而不是排队等：
                    # 他的队列项那边会取走，这边空转等待只会占住一条连接。
                    log.debug("user %s 已被另一个 worker 接手", user_id[:8])
                    continue
                try:
                    total += await _run_for_user(orchestrator, repo, user_id)
                except Exception:
                    # 一个用户跑挂了不能带走整个进程 —— 那会变成 CrashLoopBackOff，
                    # 所有人都不再被处理。退避后重试，日志留全栈。
                    cooling[user_id] = time.monotonic() + settings.user_error_backoff_seconds
                    log.exception(
                        "user %s 的这一轮失败，%.0fs 内不再重试",
                        user_id[:8],
                        settings.user_error_backoff_seconds,
                    )

    log.info("收到停止信号，退出常驻循环")
    return total


def _stop_event() -> asyncio.Event:
    """SIGINT/SIGTERM → 置位。SIGTERM 是 k8s 滚动更新与 KEDA 缩容的那一下。"""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _from_thread(_signum: int, _frame: object) -> None:
        # Windows 回退路径：信号处理器跑在别的线程上，必须 call_soon_threadsafe
        # 回到事件循环里置位，直接 stop.set() 是跨线程碰 asyncio 对象。
        loop.call_soon_threadsafe(stop.set)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows 的 ProactorEventLoop 不支持 add_signal_handler。
            signal.signal(sig, _from_thread)
    return stop


async def _sleep_unless_stopped(stop: asyncio.Event, seconds: float) -> None:
    """睡 `seconds`，但停止信号一来立刻返回 —— 不让 Ctrl-C 等满一个轮询周期。"""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


_LOCK_CLASS = 0x424C
"""advisory lock 的命名空间（'BL'）。两参数形式，第二个参数是 user_id 的 hash ——
换成单参数形式就会和数据库里任何别的 advisory lock 抢同一个键空间。"""


@asynccontextmanager
async def _user_lock(pool: asyncpg.Pool, user_id: str) -> AsyncGenerator[bool]:
    """同一个用户同时只有一个 worker 在跑。

    **多副本之前不需要，现在需要。** 以前一次 CronJob = 一个进程；现在 KEDA 会拉起
    最多 3 个常驻副本，而存量 lane 不走队列 —— 它是一条 SQL，每个副本都会查到同一批
    失效候选，于是同一套房被评两次、钱花两份。队列项本身是互斥的（`FOR UPDATE SKIP
    LOCKED` / Service Bus 的锁），失效查询不是。

    advisory lock 是会话级的，所以必须独占一条连接直到这一轮结束；进程死掉时连接断开，
    锁自动释放 —— 不会留下需要人工清理的僵尸锁。
    """
    async with pool.acquire() as conn:
        acquired = bool(
            await conn.fetchval(
                "SELECT pg_try_advisory_lock($1, hashtext($2))", _LOCK_CLASS, user_id
            )
        )
        try:
            yield acquired
        finally:
            if acquired:
                await conn.fetchval(
                    "SELECT pg_advisory_unlock($1, hashtext($2))", _LOCK_CLASS, user_id
                )


async def _users_with_work(pool: asyncpg.Pool, queue: Queue) -> list[str]:
    """有待处理工作的用户。

    两个来源，对应两种触发：**队列**是"有人明确要这一条"，**收藏**是失效查询的
    候选池。收藏了但没有任何东西过期的用户也会被列进来 —— 为他跑一次失效查询是
    一条 SQL，比维护一张"谁需要跑"的状态表便宜得多，也不会漏。
    """
    users = await queue.pending_users()
    for user_id in await _users_with_favorites(pool):
        if user_id not in users:
            users.append(user_id)
    return users


async def _users_with_favorites(pool: asyncpg.Pool) -> list[str]:
    """存量 lane 的候选池 —— 有 active 收藏的人。

    只有收藏才是候选（§5.1.4）：浏览过不算，取消收藏之后也不算。
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT user_id FROM favorite WHERE status = $1",
            FavoriteStatus.ACTIVE.value,
        )
    return [r["user_id"] for r in rows]


def cli() -> None:
    parser = argparse.ArgumentParser(prog="bluebower-worker")
    parser.add_argument(
        "--variant",
        default=None,
        help="消融臂：no_market_baseline | fixed_depth（默认 baseline，即完整流水线）",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="跑一轮就退出（默认常驻消费队列）",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.variant, once=args.once)))


if __name__ == "__main__":
    cli()
