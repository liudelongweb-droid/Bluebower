"""Google SSO 的三个端点。design.md §9.4，机制见 `..auth` 的模块 docstring。

    GET /auth/google/start?redirect_uri=...   → 302 到 Google 同意页
    GET /auth/google/callback?code&state      → 302 回 redirect_uri，token 在 fragment 里
    GET /auth/me                              → 当前会话对应的人

**用户的落库刻意不走 `Repo`。** Repo 是 worker 与 API 共用的领域存储层，而 worker
永远不会去认证一个人 —— 把 `upsert_user` 放进去，等于让编排器依赖一个它用不到的
概念。这里按 `routers/listings.py` 的既有做法直接写裸 SQL。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from ..auth import (
    GOOGLE_AUTH_URL,
    GOOGLE_TOKEN_URL,
    AuthUser,
    CurrentUser,
    GoogleIdentity,
    check_redirect,
    mint_session,
    parse_allowlist,
    sign_state,
    verify_google_id_token,
    verify_state,
)
from ..deps import ApiSettings, PoolDep, SettingsDep, as_user

router = APIRouter(prefix="/auth", tags=["auth"])


class Me(BaseModel):
    id: str
    email: str
    display_name: str | None = None
    picture_url: str | None = None


def _require_config(settings: ApiSettings) -> str:
    """三项配置缺一不可。返回 jwt_secret 省得调用方再取一次。

    503 而不是 500：这是"本部署没开登录"，不是"登录坏了"。
    """
    missing = [
        name
        for name, value in (
            ("GOOGLE_CLIENT_ID", settings.google_client_id),
            ("GOOGLE_CLIENT_SECRET", settings.google_client_secret),
            ("JWT_SECRET", settings.jwt_secret),
        )
        if not value
    ]
    if missing:
        raise HTTPException(503, f"SSO is not configured: {', '.join(missing)} missing")
    return settings.jwt_secret


@router.get("/google/start")
async def start(
    settings: SettingsDep,
    redirect_uri: str = Query(description="Where to send the browser once signed in."),
) -> RedirectResponse:
    """发起登录。`redirect_uri` 必须在白名单里 —— 见 `auth.check_redirect`。"""
    secret = _require_config(settings)
    check_redirect(redirect_uri, parse_allowlist(settings.auth_redirect_allowlist))

    query = urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": settings.google_redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": sign_state(secret, redirect_uri),
            # 每次都要 id_token，且拿到 email 就够 —— 不申请任何 Google 数据权限。
            "prompt": "select_account",
        }
    )
    return RedirectResponse(f"{GOOGLE_AUTH_URL}?{query}", status_code=302)


async def _exchange_code(settings: ApiSettings, code: str) -> GoogleIdentity:
    """授权码 → Google 身份。这一步用 client secret，只在服务端发生。"""
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if response.status_code != 200:
        # 把 Google 的原文带出来 —— 这一步最常见的失败是 redirect_uri 与 Console
        # 里登记的不一致，而 Google 的报文会直接点名，藏起来只会让人瞎猜。
        raise HTTPException(502, f"Google token exchange failed: {response.text[:300]}")
    body: dict[str, Any] = response.json()
    id_token = body.get("id_token")
    if not isinstance(id_token, str):
        raise HTTPException(502, "Google response carried no id_token")
    return verify_google_id_token(id_token, settings.google_client_id)


async def _upsert_user(pool: Any, identity: GoogleIdentity) -> str:
    """按 `google_sub` 落库，返回我们自己的 user id。

    冲突键是 `google_sub` 而不是 email —— 见迁移 `0011_app_user` 的说明。
    展示字段每次登录都刷新（人会改头像和名字），`created_at` 不动。
    """
    now = datetime.now(UTC)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO app_user (id, google_sub, email, display_name, picture_url,
                                  created_at, last_seen_at)
            VALUES ($1, $2, $3, $4, $5, $6, $6)
            ON CONFLICT (google_sub) DO UPDATE
               SET email        = EXCLUDED.email,
                   display_name = EXCLUDED.display_name,
                   picture_url  = EXCLUDED.picture_url,
                   last_seen_at = EXCLUDED.last_seen_at
            RETURNING id
            """,
            str(uuid.uuid4()),
            identity.sub,
            identity.email,
            identity.display_name,
            identity.picture_url,
            now,
        )
    return str(row["id"])


@router.get("/google/callback")
async def callback(
    settings: SettingsDep,
    pool: PoolDep,
    code: str = Query(),
    state: str = Query(),
) -> RedirectResponse:
    """Google 回调。校验 state → 换码 → 落库 → 带着会话 token 跳回客户端。

    **token 放在 fragment（`#`）而不是 query（`?`）**：fragment 不会被浏览器发到
    任何服务端，也不进 Referer 和服务器访问日志。`launchWebAuthFlow` 拿到的是
    整个 URL，两种都读得到，所以这里没有代价。
    """
    secret = _require_config(settings)
    redirect_uri = verify_state(secret, state)
    # state 是我们自己签的，但白名单可能在这次登录的 5 分钟里被改小。以**当前**
    # 白名单为准再查一次 —— 撤销一个回跳地址应当立刻生效。
    check_redirect(redirect_uri, parse_allowlist(settings.auth_redirect_allowlist))

    identity = await _exchange_code(settings, code)
    user_id = await _upsert_user(pool, identity)
    token, expires_in = mint_session(
        secret,
        AuthUser(id=user_id, email=identity.email),
        timedelta(hours=settings.session_ttl_hours),
    )
    fragment = urlencode({"token": token, "expires_in": expires_in})
    return RedirectResponse(f"{redirect_uri}#{fragment}", status_code=302)


@router.get("/me", response_model=Me)
async def me(user: CurrentUser, pool: PoolDep) -> Me:
    """当前会话对应的人。**这是目前唯一需要认证的端点**。

    它同时是扩展验证登录成功的探针：token 能换回一个 email，说明整条链路
    （state 签名 → Google → 落库 → 会话签发 → 会话校验）都通了。
    """
    async with as_user(pool, user.id) as conn:
        row = await conn.fetchrow(
            "SELECT id, email, display_name, picture_url FROM app_user WHERE id = $1",
            user.id,
        )
    if row is None:
        # 会话签名有效但人没了 —— 账号被删过。401 让客户端重新登录。
        raise HTTPException(401, "user no longer exists")
    return Me(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        picture_url=row["picture_url"],
    )
