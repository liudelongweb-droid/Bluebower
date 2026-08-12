# uv 作为 builder，slim 作为 runtime。依赖层可缓存 —— 只改应用代码时不重装依赖。
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# 先只拷 manifest，让依赖层独立于源码变化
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
    uv sync --frozen --no-install-workspace --package bluebower-api

# 再拷源码并装 workspace 包本身
COPY packages/ packages/
COPY apps/api/ apps/api/

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --package bluebower-api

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
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health').status==200 else 1)"

# root_path=/api 已在应用里声明；ingress 按 /api/* 路由到这里（§9.2 同源）
CMD ["uvicorn", "bluebower_api.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
