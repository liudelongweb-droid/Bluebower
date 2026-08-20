"""DSN 归一化与队列选择。

两件事的共同点：**同一个环境变量被两套生态读**，而它们对同一个概念的写法不同。
出错时的表现都不是「配置写错了」，而是一个指向别处的异常 ——
`CantChangeRuntimeParamError: parameter "ssl" cannot be changed now` 长得完全
不像「你的连接串是给 SQLAlchemy 写的」。
"""

from __future__ import annotations

from bluebower_memory.db import app_role_dsn, normalize_dsn_for_asyncpg
from bluebower_memory.queue import PostgresQueue, ServiceBusQueue, build_queue

# ══════════════════════════════════════════ DSN


def test_sqlalchemy_driver_prefix_is_stripped() -> None:
    """`postgresql+asyncpg://` 是 SQLAlchemy 的写法。asyncpg 自己不认它。"""
    assert (
        normalize_dsn_for_asyncpg("postgresql+asyncpg://u:p@host:5432/db")
        == "postgresql://u:p@host:5432/db"
    )


def test_ssl_is_renamed_to_sslmode() -> None:
    """asyncpg 认 `sslmode=`；给它 `ssl=` 会被当成**服务器运行时参数**去 SET。

    这不是假想：Azure 门户复制出来的连接串就是这两种写法之一，而本仓库的
    `DATABASE_URL` 同时喂给 asyncpg（应用）和 SQLAlchemy（alembic）。
    """
    assert (
        normalize_dsn_for_asyncpg("postgresql://u:p@host/db?ssl=require")
        == "postgresql://u:p@host/db?sslmode=require"
    )


def test_an_already_correct_dsn_is_left_alone() -> None:
    dsn = "postgresql://u:p@host/db?sslmode=require"
    assert normalize_dsn_for_asyncpg(dsn) == dsn


def test_both_transformations_apply_together() -> None:
    """Azure 上最常见的那一种：SQLAlchemy 前缀 + ssl 参数，两个问题同时存在。"""
    assert (
        normalize_dsn_for_asyncpg(
            "postgresql+asyncpg://u:p@x.postgres.database.azure.com/db?ssl=require"
        )
        == "postgresql://u:p@x.postgres.database.azure.com/db?sslmode=require"
    )


def test_ssl_inside_a_second_parameter_is_also_renamed() -> None:
    """`&ssl=` 与 `?ssl=` 都要处理 —— 只认问号的话，多参数连接串会静默漏掉。"""
    out = normalize_dsn_for_asyncpg("postgresql://u:p@host/db?application_name=x&ssl=require")
    assert out.endswith("&sslmode=require")


def test_a_password_containing_ssl_is_not_mangled() -> None:
    """归一化只动查询参数。密码里恰好含 `ssl=` 的话改写它会让连接直接失败，
    而错误信息会是「密码错误」——  指向一个完全不存在的问题。"""
    dsn = "postgresql://u:pass%3Dssl%3Dx@host/db"
    assert normalize_dsn_for_asyncpg(dsn) == dsn


# ══════════════════════════════════════════ 队列选择


def test_no_connection_string_selects_the_postgres_queue() -> None:
    """本地开发没有 Service Bus 模拟器，所以空连接串必须落到 Postgres 实现 ——
    这是 compose 里不起 Service Bus 的前提。"""
    assert isinstance(build_queue(None, "", "q"), PostgresQueue)  # type: ignore[arg-type]
    assert isinstance(build_queue(None, None, "q"), PostgresQueue)  # type: ignore[arg-type]


def test_a_connection_string_selects_service_bus() -> None:
    """一个开关切换两种环境。给了连接串还回退到 Postgres 的话，生产环境会安静地
    用一张本地表当队列 —— KEDA 按 Service Bus 深度伸缩，于是 worker 永远不扩。"""
    conn = "Endpoint=sb://example.servicebus.windows.net/;SharedAccessKeyName=k;SharedAccessKey=v"
    assert isinstance(build_queue(None, conn, "q"), ServiceBusQueue)  # type: ignore[arg-type]


# ══════════════════════════════════════════ 受限角色的连接串


def test_app_role_dsn_keeps_sslmode() -> None:
    """**丢掉 query 参数是这里唯一致命的错。** Azure 的连接串带 `sslmode=require`，
    没有它连不上，而 asyncpg 报的是「服务端不支持 SSL」—— 完全不指向"连接串被重拼过"。
    """
    dsn = app_role_dsn(
        "postgresql+asyncpg://owner:pw@bluebower.postgres.database.azure.com:5432/bb"
        "?sslmode=require",
        "s3cret",
    )
    assert dsn == (
        "postgresql://bluebower_app:s3cret@bluebower.postgres.database.azure.com:5432/bb"
        "?sslmode=require"
    )


def test_app_role_dsn_escapes_the_password() -> None:
    """手填的口令里出现 `@` 或 `:` 时，不转义会把主机名解析到别处去。"""
    dsn = app_role_dsn("postgresql://owner:pw@localhost:5432/bb", "p@ss:w/rd")
    assert "@localhost:5432" in dsn
    assert "p%40ss%3Aw%2Frd" in dsn


def test_app_role_dsn_survives_a_missing_port() -> None:
    dsn = app_role_dsn("postgresql://owner:pw@localhost/bb", "x")
    assert dsn == "postgresql://bluebower_app:x@localhost/bb"
