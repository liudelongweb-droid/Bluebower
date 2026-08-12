# agent-worker —— **批处理任务，不是常驻服务**（§8.2）。
# KEDA 按 Service Bus 队列深度伸缩，空闲缩到 0。
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock* ./
COPY packages/contracts/pyproject.toml   packages/contracts/
COPY packages/telemetry/pyproject.toml   packages/telemetry/
COPY packages/memory/pyproject.toml      packages/memory/
COPY packages/collector/pyproject.toml   packages/collector/
COPY packages/curator/pyproject.toml     packages/curator/
COPY packages/bower/pyproject.toml       packages/bower/
COPY apps/api/pyproject.toml             apps/api/
COPY apps/worker/pyproject.toml          apps/worker/

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-workspace --package bluebower-worker

COPY packages/ packages/
COPY apps/worker/ apps/worker/

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package bluebower-worker

# ───────────────────────────────────────────────────────── runtime
FROM python:3.13-slim-bookworm

RUN groupadd --system --gid 1001 app \
 && useradd --system --uid 1001 --gid app app

WORKDIR /app
COPY --from=builder --chown=app:app /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER app

# 无 EXPOSE、无 HEALTHCHECK —— 它是任务型进程，不监听端口。
# pod 随时可能被驱逐，恢复靠：领域表终态跳过（粗）+ Redis checkpoint 续跑（细）。
CMD ["bluebower-worker"]
