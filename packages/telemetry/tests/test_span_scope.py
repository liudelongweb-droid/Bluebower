"""属于某个人的 span 要在那个人的作用域里写。design.md §6.1 / 迁移 0015–0016。

## 这条测试在防什么

API 从迁移 0016 起以 `bluebower_app` 登录，而 `trace_span` 挂着 RLS 策略。实测四种
写法只有一种能过：

    裸 acquire + user_id=None        InsufficientPrivilegeError
    裸 acquire + user_id=<某人>       InsufficientPrivilegeError
    scope_to_user + user_id=<某人>    ✅
    scope_to_user + user_id=None     InsufficientPrivilegeError

失败方式很难看见：写库在 drain 任务里，异常被 `_drain` 捕获后只留一行日志，
**请求照常成功、模型照常收费**，只是那笔钱从此不在账上 —— 而 §3.6 的预算熔断和
按人日额度读的正是这张表。

不连数据库：塞一个假连接，只看**发了哪几句、顺序对不对**。RLS 本身由
`packages/memory/tests/test_rls_scope.py` 对着真库验。
"""

from __future__ import annotations

from typing import Any

import pytest
from bluebower_telemetry.processor import PostgresRedisSpanProcessor


class _Conn:
    """记下这条连接上发生过什么。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(self, query: str, *args: Any) -> None:
        self.calls.append("insert" if query.lstrip().startswith("INSERT") else query)


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def acquire(self) -> Any:
        conn = self._conn

        class _Ctx:
            async def __aenter__(self) -> _Conn:
                return conn

            async def __aexit__(self, *exc: object) -> None:
                return None

        return _Ctx()


@pytest.fixture
def parts() -> tuple[_Conn, list[str]]:
    return _Conn(), []


def _processor(conn: _Conn, log: list[str], *, scoped: bool) -> PostgresRedisSpanProcessor:
    async def scope(_: Any, user_id: str) -> None:
        log.append(f"scope:{user_id}")
        conn.calls.append("scope")

    async def reset(_: Any) -> None:
        log.append("reset")
        conn.calls.append("reset")

    processor = PostgresRedisSpanProcessor.__new__(PostgresRedisSpanProcessor)
    processor._pool = _Pool(conn)  # type: ignore[attr-defined]
    processor._scope = scope if scoped else None  # type: ignore[attr-defined]
    processor._reset = reset if scoped else None  # type: ignore[attr-defined]
    return processor


ROW = (
    "span",
    None,
    "trace",
    None,
    None,
    "llm.criterion_proposal",
    None,
    None,
    1,
    "OK",
    None,
    {},
    None,
    None,
    "user-1",
)


@pytest.mark.asyncio
async def test_a_users_span_is_written_inside_their_scope(parts: tuple[_Conn, list[str]]) -> None:
    """**本文件最重要的一条。** 顺序必须是 scope → insert → reset。"""
    conn, log = parts
    await _processor(conn, log, scoped=True).write_span(ROW, owner="user-1")

    assert conn.calls == ["scope", "insert", "reset"]
    assert log == ["scope:user-1", "reset"]


@pytest.mark.asyncio
async def test_the_scope_is_reset_even_when_the_insert_fails(
    parts: tuple[_Conn, list[str]],
) -> None:
    """连接是池子里的，不还原就带着 `bluebower_app` 和别人的 `app.user_id` 去服务
    下一个请求 —— 那比写不进去严重得多。"""
    conn, log = parts
    processor = _processor(conn, log, scoped=True)

    async def boom(query: str, *args: Any) -> None:
        conn.calls.append("insert")
        raise RuntimeError("insert failed")

    conn.execute = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await processor.write_span(ROW, owner="user-1")

    assert conn.calls == ["scope", "insert", "reset"]


@pytest.mark.asyncio
async def test_a_system_span_never_gets_scoped(parts: tuple[_Conn, list[str]]) -> None:
    """归属为空 = 系统路径（队列、迁移、跨用户统计）。它不属于任何人，
    `app.user_id` 无从设起，只能以 owner 身份写。"""
    conn, log = parts
    await _processor(conn, log, scoped=True).write_span(ROW, owner=None)

    assert conn.calls == ["insert"]


@pytest.mark.asyncio
async def test_without_hooks_the_behaviour_is_the_old_bare_acquire(
    parts: tuple[_Conn, list[str]],
) -> None:
    """worker / 脚本 / eval 都是 owner 身份，RLS 对 owner 不生效 —— 它们不传钩子，
    行为必须与加这个参数之前逐字相同。"""
    conn, log = parts
    await _processor(conn, log, scoped=False).write_span(ROW, owner="user-1")

    assert conn.calls == ["insert"]
