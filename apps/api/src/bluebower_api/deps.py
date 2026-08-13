"""生命周期与依赖注入。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

import asyncpg
from bluebower_memory import (
    DB_PUBSUB,
    PostgresQueue,
    Queue,
    Repo,
    build_queue,
    create_pool,
    create_redis,
)
from fastapi import Depends, FastAPI, Request
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://bluebower:dev@localhost:5432/bluebower"
    redis_url: str = "redis://localhost:6379"
    service_bus_connection_string: str = ""
    service_bus_queue_name: str = "bluebower-incremental"
    progress_channel: str = "bluebower:progress"

    # §9.4 认证：ingress 层由 oauth2-proxy + Entra ID 承担，应用只校验它注入的头。
    # 留一个 JWT 校验开关备用（若改走 MSAL 前端直连）。
    auth_required: bool = False
    entra_tenant_id: str = ""
    entra_audience: str = ""


@dataclass(slots=True)
class AppState:
    pool: asyncpg.Pool
    redis: Redis | None
    """None = 开发期无 Redis。唯一消费者是 §9 的 SSE 进度流（routers/runs.py）。"""
    repo: Repo
    queue: Queue
    settings: ApiSettings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = ApiSettings()
    pool = await create_pool(settings.database_url)
    # REDIS_URL 为空 = 开发期无 Redis。只影响 §9 的 SSE 进度流（它是 pub/sub 的
    # 唯一消费者）；看板、偏好、评估三条读路径全走 Postgres，不受影响。
    redis = create_redis(settings.redis_url, db=DB_PUBSUB) if settings.redis_url else None
    queue = build_queue(
        pool,
        settings.service_bus_connection_string or None,
        settings.service_bus_queue_name,
    )
    if isinstance(queue, PostgresQueue):
        await queue.setup()

    app.state.bb = AppState(pool=pool, redis=redis, repo=Repo(pool), queue=queue, settings=settings)
    try:
        yield
    finally:
        if redis is not None:
            await redis.aclose()
        await pool.close()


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


RepoDep = Annotated[Repo, Depends(get_repo)]
PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]
QueueDep = Annotated[Queue, Depends(get_queue)]
SettingsDep = Annotated[ApiSettings, Depends(get_settings)]
RedisDep = Annotated[Redis | None, Depends(get_redis)]
