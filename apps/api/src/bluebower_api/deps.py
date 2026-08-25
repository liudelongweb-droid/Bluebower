"""生命周期与依赖注入。"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any

import asyncpg
from anthropic import AsyncAnthropic
from bluebower_memory import (
    DB_PUBSUB,
    Queue,
    Repo,
    build_queue,
    create_pool,
    create_redis,
    reset_scope,
    scope_to_user,
)
from bluebower_telemetry import (
    InstrumentedAnthropic,
    PostgresRedisSpanProcessor,
    bind_user,
    init_tracing,
)
from fastapi import Depends, FastAPI, Request
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis

# auth 不 import deps（它只从 `request.app.state` 取配置），所以这个方向没有环。
from .auth import CurrentUser

log = logging.getLogger("bluebower.api")


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://bluebower:dev@localhost:5432/bluebower"
    """回退用的连接串 —— 与 worker、迁移、脚本共用的那个 owner 账号。"""

    app_database_url: str = ""
    """**API 应该用的连接串**：受限角色 `bluebower_app`（迁移 0016）。

    留空则回退到 `database_url` 并在启动时告警。回退是为了本地开发不被卡住
    （新克隆的仓库还没跑过 `scripts/provision_db_roles.py`），但它意味着 API 正
    以 owner 身份连库 —— RLS 策略对 owner 不生效，`Repo.for_user()` 里的 SET ROLE
    仍在，可这时它防的只是代码写错，不再是"进程拿不到别人的数据"。

    ⚠️ 面向真实用户时必须设。它是 §8.4「无长期密钥」之外的另一半：
    对外那一面的进程不该持有能改 schema、能读所有人数据的凭据。"""
    redis_url: str = "redis://localhost:6379"
    school_zones_zip: str = "data/school-zones/school_zones.zip"
    """学区多边形。与 worker 的同名设置一致 —— 缺席时 /zones 返回 503，
    准则照常可编辑，只是没有候选名单。"""
    anthropic_api_key: str = ""
    """空 = 不配 key。只影响 `POST /criteria/propose`（自由输入的解构），
    看板、偏好、评估三条读路径都不调模型。"""
    service_bus_connection_string: str = ""
    service_bus_queue_name: str = "bluebower-incremental"
    progress_channel: str = "bluebower:progress"

    # ── §9.4 认证。见 auth.py 的模块 docstring。
    #
    # 原先这里假设 ingress 的 oauth2-proxy + Entra ID 挡在前面，应用只读它注入的
    # 头 —— 前提是单用户。面向多用户之后前提没了：**浏览器扩展没有 ingress 可以
    # 挡在前面**，它得自己拿一个能带在请求上的凭证，而且必须和看板是同一套身份。
    # 于是认证落回本服务：Google OIDC + 自签会话 JWT。
    auth_required: bool = False
    """⚠️ **没有任何端点读它，而且大概率不需要它了。**

    按人的那些路由要 `CurrentUser`，也就是说它们**已经**要求带 token —— 不带就是
    401，与这个开关无关；扩展与看板都带（§9.4）。它唯一还剩的用途是把
    `/evals/*`、`/zones` 这类目前匿名可读的路径也关起来。真要那么做时，更直接的写法
    是给那几条路由加上 `CurrentUser`，而不是留一个全局开关 —— 留着它是因为改配置
    形状比删一个字段贵。"""

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/auth/google/callback"
    """必须与 Google Cloud Console 里登记的**完全一致**，包括 `/api` 前缀 ——
    FastAPI 的 `root_path="/api"` 只影响生成的文档，不会改写这个值。"""

    auth_redirect_allowlist: str = ""
    """逗号分隔的完整回跳 URI。扩展那条形如
    `https://<扩展 id>.chromiumapp.org/cb`。
    ⚠️ 空 = 谁都不许回跳，登录会在 start 那一步就被拒。这是刻意的默认值：
    见 `auth.check_redirect` 里为什么不能放宽成域名通配。"""

    jwt_secret: str = ""
    """会话与 state 的签名密钥。空 = 登录整条路返回 503。"""
    session_ttl_hours: int = 720
    """30 天。扩展没有刷新令牌流程，过短会让人每周重新登录一次；真正的护栏是
    下一步的 per-user 配额，而不是把会话弄短。"""


@dataclass(slots=True)
class AppState:
    pool: asyncpg.Pool
    redis: Redis | None
    """None = 开发期无 Redis。唯一消费者是 §9 的 SSE 进度流（routers/runs.py）。"""
    repo: Repo
    queue: Queue
    settings: ApiSettings
    spans: PostgresRedisSpanProcessor
    """把这个进程的 span 写进 `trace_span`。

    ⚠️ **在此之前 API 根本没初始化过 tracing**，于是它发出的每一次模型调用都落在
    OTel 的 no-op tracer 上：`InstrumentedAnthropic` 照常算了成本、设了 attribute，
    然后那条 span 消失。实测 423 行 `trace_span` 里 `llm.criterion_proposal` 一条
    都没有 —— 而那个端点已经上线很久了。

    后果不只是「报表少一块」：§3.6 的预算熔断和按人日额度读的都是这张表，
    交互式调用于是完全不受任何额度约束。
    """

    anthropic: InstrumentedAnthropic | None
    """None = 没配 ANTHROPIC_API_KEY。

    **API 进程此前从不调模型** —— 所有模型调用都在 worker 里，离线、批量、
    失败就把候选标降级。解构是第一个交互式调用：用户在等，失败要让用户看见，
    成本也不归属任何一次 run。仍然走 `InstrumentedAnthropic` 而非裸 SDK，
    否则这笔钱不会出现在成本核算里。
    """


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = ApiSettings()
    if settings.app_database_url:
        dsn = settings.app_database_url
    else:
        dsn = settings.database_url
        log.warning(
            "APP_DATABASE_URL 未设 —— API 正以 owner 身份连库，RLS 策略对它不生效。"
            " 跑一次 `uv run python scripts/provision_db_roles.py --generate`。"
        )
    pool = await create_pool(dsn)
    # REDIS_URL 为空 = 开发期无 Redis。只影响 §9 的 SSE 进度流（它是 pub/sub 的
    # 唯一消费者）；看板、偏好、评估三条读路径全走 Postgres，不受影响。
    redis = create_redis(settings.redis_url, db=DB_PUBSUB) if settings.redis_url else None
    queue = build_queue(
        pool,
        settings.service_bus_connection_string or None,
        settings.service_bus_queue_name,
    )
    # ⚠️ **这里不建表。** `work_queue` 的 DDL 要 owner 权限，而 API 降权之后没有 ——
    # 建表是 worker 与 `scripts/bootstrap_local.py` 的事。新库上先跑 bootstrap，
    # 否则第一次收藏会撞 UndefinedTableError（`/runs/queue` 已经把它当成
    # 「另一种部署」优雅处理了）。

    anthropic = (
        InstrumentedAnthropic(AsyncAnthropic(api_key=settings.anthropic_api_key))
        if settings.anthropic_api_key
        else None
    )

    # ⚠️ `scope` / `reset` 不能省。API 以 `bluebower_app` 登录（迁移 0016），而
    # `trace_span` 挂着 RLS 策略 —— 裸连接写属于某个人的 span 会吃
    # `InsufficientPrivilegeError`。worker 与脚本是 owner，不需要传。
    spans = await init_tracing(
        pool,
        redis,
        service_name="bluebower-api",
        scope=scope_to_user,
        reset=reset_scope,
    )

    app.state.bb = AppState(
        pool=pool,
        redis=redis,
        repo=Repo(pool),
        queue=queue,
        settings=settings,
        spans=spans,
        anthropic=anthropic,
    )
    try:
        yield
    finally:
        # 顺序不能反：先排空队列再停 drain 任务，否则关服务时在途的 span 直接丢 ——
        # 而最后那几条往往正是刚花过钱的那几条（见 `traced` 的 docstring）。
        await spans.flush()
        spans.shutdown()
        if redis is not None:
            await redis.aclose()
        await pool.close()


@asynccontextmanager
async def as_user(pool: asyncpg.Pool, user_id: str) -> AsyncGenerator[Any]:
    """取一条连接并绑上归属 —— **RLS 从这一句起生效**（迁移 0015）。

    路由里 `as_user(pool, user.id)` 与 `pool.acquire()` 是两种连接，差别不是风格：
    前者切到 `bluebower_app` 角色，策略把每个查询限制在这个人的行上；后者仍是
    owner，绕过策略。所以直接写 `pool.acquire()` 的地方都是**有意为之的系统路径**
    （登录时按 Google sub 找人 —— 那时还不知道自己是谁；eval 跨用户算指标），
    一眼能数得过来。

    ⚠️ 忘了用它的后果是**查不到**，不是查到别人的：策略比较的是
    `current_setting('app.user_id', true)`，没设时它是 NULL。
    """
    async with pool.acquire() as conn:
        await scope_to_user(conn, user_id)
        try:
            yield conn
        finally:
            # 连接池不会替我们还原角色 —— 理由见 reset_scope 的 docstring。
            await reset_scope(conn)


def _state(request: Request) -> AppState:
    return request.app.state.bb  # type: ignore[no-any-return]


def get_repo(state: Annotated[AppState, Depends(_state)]) -> Repo:
    return state.repo


def get_pool(state: Annotated[AppState, Depends(_state)]) -> asyncpg.Pool:
    return state.pool


def get_queue(state: Annotated[AppState, Depends(_state)]) -> Queue:
    return state.queue


def get_settings(state: Annotated[AppState, Depends(_state)]) -> ApiSettings:
    return state.settings


def get_redis(state: Annotated[AppState, Depends(_state)]) -> Redis | None:
    return state.redis


async def get_anthropic(
    state: Annotated[AppState, Depends(_state)], user: CurrentUser
) -> AsyncGenerator[InstrumentedAnthropic | None]:
    """模型客户端，**并且把这次调用的花费绑到人身上**。

    ## 为什么绑定发生在这里，而不是各个端点里

    `bind_user` 设的 contextvar 是 span 归属的唯一来源（`ambient_user`），而没有
    归属的 span 在 API 里**根本写不进去**（`trace_span` 的 RLS 策略）。也就是说
    「忘了绑」的后果不是漏记一条，是那次调用彻底不留痕迹 —— 花了钱，账上没有。

    把它挂在客户端这个依赖上，这件事就不需要记得了：**拿不到客户端就发不出调用，
    而拿客户端的路径上一定绑好了人**。写在每个端点里则是另一类要求 —— 漏掉一处
    不报错，只是那个端点从此免费。

    异步生成器而不是普通 `def`：FastAPI 把同步依赖丢进线程池，contextvar 设在那边
    的线程里，端点所在的协程读不到 —— 症状与压根没绑一模一样。
    """
    with bind_user(user.id):
        yield state.anthropic


RepoDep = Annotated[Repo, Depends(get_repo)]
PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]
QueueDep = Annotated[Queue, Depends(get_queue)]
SettingsDep = Annotated[ApiSettings, Depends(get_settings)]
RedisDep = Annotated[Redis | None, Depends(get_redis)]
AnthropicDep = Annotated[InstrumentedAnthropic | None, Depends(get_anthropic)]
