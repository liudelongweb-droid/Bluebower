"""认证的纯函数部分。不连数据库、不发网络请求，因此标 smoke。

这里测的都是**签名与校验**的边界：签名对不对、过期算不算、白名单严不严、
串号能不能进来。真正的 OAuth 往返只能手工验，但这几条是它的前提 ——
它们一旦松掉，整条链路上没有任何别的地方会拦住。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from bluebower_api.auth import (
    ALGORITHM,
    AuthUser,
    check_redirect,
    mint_session,
    parse_allowlist,
    sign_state,
    verify_google_id_token,
    verify_session,
    verify_state,
)
from fastapi import HTTPException

pytestmark = pytest.mark.smoke

SECRET = "test-secret"
CLIENT_ID = "123.apps.googleusercontent.com"
NOW = datetime.now(UTC).replace(microsecond=0)
"""锚在运行时刻，不写死日期。

写死一个未来的时间点会让签发出来的 token 带一个未来的 `iat` —— PyJWT 会以
`ImmatureSignatureError` 拒收它（见 `test_future_iat_is_rejected`），于是"往返"
这类测试今天过、明天挂，而失败信息指向的是过期逻辑，跟真正的原因差得很远。
"""
EXT = "https://abcdefghijklmnop.chromiumapp.org/cb"


# ────────────────────────────────────────────────────────────── state


def test_state_roundtrip() -> None:
    assert verify_state(SECRET, sign_state(SECRET, EXT)) == EXT


def test_state_expires() -> None:
    stale = sign_state(SECRET, EXT, now=NOW - timedelta(hours=1))
    with pytest.raises(HTTPException) as exc:
        verify_state(SECRET, stale)
    assert exc.value.status_code == 400


def test_state_rejects_other_secret() -> None:
    """换个密钥签的 state 必须过不了 —— 否则任何人都能自造一次登录回跳。"""
    forged = sign_state("attacker-secret", EXT)
    with pytest.raises(HTTPException) as exc:
        verify_state(SECRET, forged)
    assert exc.value.status_code == 400


def test_state_is_unique_per_call() -> None:
    """同一秒内发起的两次登录要能区分（jti）。"""
    assert sign_state(SECRET, EXT, now=NOW) != sign_state(SECRET, EXT, now=NOW)


# ────────────────────────────────────────────────────────────── 回跳白名单


def test_allowlist_parsing_ignores_blanks() -> None:
    assert parse_allowlist(f" {EXT} , ,https://app.example/cb ") == (
        EXT,
        "https://app.example/cb",
    )


def test_redirect_must_match_exactly() -> None:
    check_redirect(EXT, (EXT,))  # 不抛即通过


def test_redirect_rejects_sibling_extension() -> None:
    """**这条是整个模块最重要的一测。**

    `chromiumapp.org` 下每个已安装扩展都有一个地址。放宽成域名匹配的话，任何
    第三方扩展都能把用户送进我们的登录流程然后收下一个合法会话 token。
    """
    other = "https://zzzzzzzzzzzzzzzz.chromiumapp.org/cb"
    with pytest.raises(HTTPException) as exc:
        check_redirect(other, (EXT,))
    assert exc.value.status_code == 400


def test_redirect_rejects_when_allowlist_empty() -> None:
    with pytest.raises(HTTPException):
        check_redirect(EXT, ())


# ────────────────────────────────────────────────────────────── 会话


def test_session_roundtrip() -> None:
    user = AuthUser(id="u-1", email="someone@example.com")
    token, expires_in = mint_session(SECRET, user, timedelta(hours=2), now=NOW)
    assert expires_in == 7200
    assert verify_session(SECRET, token) == user


def test_session_rejects_other_secret() -> None:
    token, _ = mint_session("attacker-secret", AuthUser("u-1", "a@b.c"), timedelta(hours=1))
    with pytest.raises(HTTPException) as exc:
        verify_session(SECRET, token)
    assert exc.value.status_code == 401


def test_future_iat_is_rejected() -> None:
    """签发时刻在未来的会话不算数 —— 时钟被拨快的机器签不出可用的 token。"""
    token, _ = mint_session(
        SECRET, AuthUser("u-1", "a@b.c"), timedelta(hours=1), now=NOW + timedelta(days=1)
    )
    with pytest.raises(HTTPException) as exc:
        verify_session(SECRET, token)
    assert exc.value.status_code == 401


def test_expired_session_is_401_not_400() -> None:
    """401 才会让客户端去重新登录；400 会被当成"请求写错了"而不重试。"""
    token, _ = mint_session(
        SECRET, AuthUser("u-1", "a@b.c"), timedelta(hours=1), now=NOW - timedelta(days=2)
    )
    with pytest.raises(HTTPException) as exc:
        verify_session(SECRET, token)
    assert exc.value.status_code == 401


# ────────────────────────────────────────────────────────────── Google id_token


def _google_token(**overrides: object) -> str:
    claims: dict[str, object] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "108120915748",
        "email": "someone@gmail.com",
        "name": "Someone",
        "picture": "https://lh3.googleusercontent.com/a/x",
        "exp": int((NOW + timedelta(hours=1)).timestamp()),
    }
    claims.update(overrides)
    # 签名用什么密钥无所谓 —— 被验的那一侧刻意不验签（见 verify_google_id_token
    # 的 docstring：token 是从 TLS 直连的 token 端点换回来的）。
    return jwt.encode(claims, "irrelevant", algorithm=ALGORITHM)


def test_google_identity_extracted() -> None:
    identity = verify_google_id_token(_google_token(), CLIENT_ID, now=NOW)
    assert identity.sub == "108120915748"
    assert identity.email == "someone@gmail.com"
    assert identity.display_name == "Someone"


def test_google_token_for_another_client_is_rejected() -> None:
    """串号防线：拿别的 OAuth client 的 token 来登录我们的系统。"""
    with pytest.raises(HTTPException) as exc:
        verify_google_id_token(_google_token(aud="999.apps.googleusercontent.com"), CLIENT_ID)
    assert exc.value.status_code == 502


def test_google_token_with_wrong_issuer_is_rejected() -> None:
    with pytest.raises(HTTPException):
        verify_google_id_token(_google_token(iss="https://evil.example"), CLIENT_ID, now=NOW)


def test_expired_google_token_is_rejected() -> None:
    stale = _google_token(exp=int((NOW - timedelta(hours=1)).timestamp()))
    with pytest.raises(HTTPException):
        verify_google_id_token(stale, CLIENT_ID, now=NOW)


def test_missing_optional_profile_fields_are_none() -> None:
    """名字和头像是可选的 —— 缺了不该让登录失败。"""
    identity = verify_google_id_token(
        jwt.encode(
            {
                "iss": "accounts.google.com",
                "aud": CLIENT_ID,
                "sub": "s",
                "email": "a@b.c",
                "exp": int((NOW + timedelta(hours=1)).timestamp()),
            },
            "irrelevant",
            algorithm=ALGORITHM,
        ),
        CLIENT_ID,
        now=NOW,
    )
    assert identity.display_name is None and identity.picture_url is None
