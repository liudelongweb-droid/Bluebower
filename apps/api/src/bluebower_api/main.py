"""FastAPI 应用。

**不配 CORS**（§9.2）—— 前后端通过 ingress 路径路由做同源：
    /       → frontend-service（nginx 静态文件）
    /api/*  → backend-service（本应用）
同源后 CORS 问题不存在，SSE 也无需额外处理。
"""

from __future__ import annotations

from fastapi import FastAPI

from .deps import lifespan
from .routers import auth, evals, ingest, listings, preferences, runs, zones

app = FastAPI(
    title="BlueBower API",
    version="0.1.0",
    description=(
        "Melbourne property intelligence. "
        "Contracts and the frontend TS types share one source — openapi-typescript "
        "generates the latter from this schema."
    ),
    lifespan=lifespan,
    root_path="/api",
)

app.include_router(auth.router)
app.include_router(ingest.router)
app.include_router(listings.router)
app.include_router(evals.router)
app.include_router(runs.router)
app.include_router(preferences.router)
app.include_router(zones.router)


@app.get("/health", tags=["ops"])
async def health() -> dict[str, str]:
    """K8s liveness/readiness。刻意不查数据库 —— DB 抖动不应导致 pod 被杀重启。"""
    return {"status": "ok"}


@app.get("/ready", tags=["ops"])
async def ready() -> dict[str, str]:
    """readiness 才查依赖。"""
    return {"status": "ready"}
