"""Google SSO —— 状态签名、会话签发、身份校验。design.md §9.4。

§9.4 原先写的是"单用户场景下建议 Entra ID + MSAL"，前提是只有仓库主人一个人看
看板，认证可以整个推给 ingress 的 oauth2-proxy。改成面向真实多用户之后这个前提
没了：**浏览器扩展没有 ingress 可以挡在前面**，它要自己拿到一个能带在请求上的
凭证，而看板与扩展必须是同一套身份，否则同一个人在两处会变成两个用户。

## 流程为什么绕经我们自己的服务端

扩展用 `chrome.identity.launchWebAuthFlow` 打开的**不是** Google，而是本服务的
`/auth/google/start`：

    扩展 → /auth/google/start → Google 同意页 → /auth/google/callback
         → 302 到 https://<扩展 id>.chromiumapp.org/cb#token=<会话 JWT>

好处是 client secret 只存在服务端，Google 那边只需登记**一个**重定向地址
（我们的 callback），而不是每个客户端一个；将来看板走同一对端点，只是最后跳回
的地址不同。

## state 为什么是签名的 JWT 而不是随机串 + 服务端存储

标准做法是把随机 state 存进服务端再比对，那需要一个共享存储。本服务的 Redis 是
**可选依赖**（`REDIS_URL` 为空时 SSE 进度流降级，其余照跑），为了登录把它变成硬
依赖不划算。所以 state 自带信息、自带签名、5 分钟过期：攻击者伪造不了签名，
重放窗口只有 5 分钟，且回跳地址必须精确命中白名单。

⚠️ 代价是**没有一次性保证** —— 5 分钟内同一个 state 可以用两次。要消除它就得有
服务端存储，等 Redis 成为硬依赖时再说。

## 为什么不做 PKCE

PKCE 保护的是"授权码被截获"，前提是 code_verifier 只有客户端知道。我们是
confidential client：code 由服务端凭 secret 兑换，verifier 得存在服务端 ——
又回到上面那个存储问题。签名 state + 精确回跳白名单在这个形状下等价。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})

ALGORITHM = "HS256"
STATE_TTL = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class AuthUser:
    """从会话 JWT 里读出来的调用者。"""

    id: str
    email: str


@dataclass(frozen=True, slots=True)
class GoogleIdentity:
    """Google 认过的这个人。`sub` 是身份，其余三项只是展示。"""

    sub: str
    email: str
    display_name: str | None
    picture_url: str | None


def _now() -> datetime:
    return datetime.now(UTC)


# ────────────────────────────────────────────────────────────── state


def sign_state(secret: str, redirect_uri: str, *, now: datetime | None = None) -> str:
    """签一个带回跳地址的短命 state。"""
    issued = now or _now()
    return jwt.encode(
        {
            "rd": redirect_uri,
            # nonce 让同一秒内发起的两次登录产生不同的 state。没有它，两个并发
            # 标签页会拿到字节相同的 state，日志里无法区分是哪一次回来了。
            "jti": uuid.uuid4().hex,
            "iat": int(issued.timestamp()),
            "exp": int((issued + STATE_TTL).timestamp()),
        },
        secret,
        algorithm=ALGORITHM,
    )


def verify_state(secret: str, token: str) -> str:
    """校验 state，返回其中的回跳地址。失败一律抛 400。"""
    try:
        claims: dict[str, Any] = jwt.decode(token, secret, algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(400, f"invalid state: {exc}") from exc
    redirect_uri = claims.get("rd")
    if not isinstance(redirect_uri, str):
        raise HTTPException(400, "state carries no redirect")
    return redirect_uri


def parse_allowlist(raw: str) -> tuple[str, ...]:
    """`AUTH_REDIRECT_ALLOWLIST` 是逗号分隔的**完整 URI**。"""
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def check_redirect(redirect_uri: str, allowlist: tuple[str, ...]) -> None:
    """精确匹配，不做前缀或后缀判断。

    ⚠️ **不能放宽成"任何 `*.chromiumapp.org` 都行"**。那个域名下每个已安装扩展
    都有一个地址，等于任何第三方扩展都能把用户送进我们的登录流程、然后收下一个
    合法会话 token。这里必须是运维显式登记过的那几个地址。
    """
    if redirect_uri not in allowlist:
        raise HTTPException(400, "redirect_uri is not on the allowlist")


# ────────────────────────────────────────────────────────────── 会话


def mint_session(
    secret: str, user: AuthUser, ttl: timedelta, *, now: datetime | None = None
) -> tuple[str, int]:
    """签一个会话 JWT，返回 `(token, 有效秒数)`。"""
    issued = now or _now()
    expires = issued + ttl
    token = jwt.encode(
        {
            "sub": user.id,
            "email": user.email,
            "iat": int(issued.timestamp()),
            "exp": int(expires.timestamp()),
        },
        secret,
        algorithm=ALGORITHM,
    )
    return token, int(ttl.total_seconds())


def verify_session(secret: str, token: str) -> AuthUser:
    try:
        claims: dict[str, Any] = jwt.decode(token, secret, algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(401, f"invalid session: {exc}") from exc
    subject, email = claims.get("sub"), claims.get("email")
    if not isinstance(subject, str) or not isinstance(email, str):
        raise HTTPException(401, "session carries no subject")
    return AuthUser(id=subject, email=email)


# ────────────────────────────────────────────────────────────── Google


def verify_google_id_token(
    id_token: str, client_id: str, *, now: datetime | None = None
) -> GoogleIdentity:
    """校验 Google 的 id_token 并取出身份。

    ⚠️ **这里刻意不验签**，因为这个 token 不是从浏览器重定向里捡来的，而是我们
    自己用 client secret 向 `oauth2.googleapis.com/token` 发 TLS 请求换回来的 ——
    传输通道本身已经证明了来源，Google 的文档也明说这种情况可以跳过签名校验。
    换句话说：**这个函数只对 token 端点的响应成立**，不要拿它去校验从别处收到的
    id_token，那种场景必须走 JWKS 验签。

    `aud` / `iss` / `exp` 仍然要查：它们防的不是伪造，是**串号**（拿另一个
    OAuth client 的 token 来登录我们的系统）。
    """
    moment = now or _now()
    try:
        claims: dict[str, Any] = jwt.decode(id_token, options={"verify_signature": False})
    except jwt.PyJWTError as exc:
        raise HTTPException(502, f"Google returned an unreadable id_token: {exc}") from exc

    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise HTTPException(502, f"unexpected issuer {claims.get('iss')!r}")
    if claims.get("aud") != client_id:
        raise HTTPException(502, "id_token was issued for another OAuth client")
    expires = claims.get("exp")
    if not isinstance(expires, int) or expires <= int(moment.timestamp()):
        raise HTTPException(502, "id_token has expired")

    subject, email = claims.get("sub"), claims.get("email")
    if not isinstance(subject, str) or not isinstance(email, str):
        raise HTTPException(502, "id_token carries no sub/email")
    # email_verified 为假意味着这个地址没被 Google 确认过 —— 拿它做展示可以，
    # 但它不参与身份判断（身份是 sub），所以这里不拒绝，只是不信任这个地址。
    name = claims.get("name")
    picture = claims.get("picture")
    return GoogleIdentity(
        sub=subject,
        email=email,
        display_name=name if isinstance(name, str) else None,
        picture_url=picture if isinstance(picture, str) else None,
    )


# ────────────────────────────────────────────────────────────── 依赖


def bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "missing bearer token")
    return token


def current_user(request: Request) -> AuthUser:
    settings = request.app.state.bb.settings
    secret: str = settings.jwt_secret
    if not secret:
        # 没配 secret 就不能签也不能验。返回 503 而不是 401 —— 401 会让客户端
        # 以为"再登录一次就好"，而这是服务端配置缺失，登录多少次都一样。
        raise HTTPException(503, "JWT_SECRET is not configured")
    return verify_session(secret, bearer_token(request))


CurrentUser = Annotated[AuthUser, Depends(current_user)]
