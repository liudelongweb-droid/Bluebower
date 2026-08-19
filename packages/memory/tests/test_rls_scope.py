"""连接的归属绑定与还原。迁移 0015 / `db.scope_to_user`。

**这两件事错了都不会报错。** 忘了绑 → 查不到（安全但费解）；忘了还原 → 受限角色
留在池里的那条连接上，下一个拿到它的**系统路径**安静地读到 0 行。所以这里钉的是
「发了哪些语句」，而不是查询结果。
"""

from __future__ import annotations

from typing import Any

from bluebower_memory import Repo
from bluebower_memory.db import reset_scope, scope_to_user

USER = "user-42"


class _Conn:
    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *args: Any) -> str:
        self.statements.append((" ".join(sql.split()), args))
        return "SELECT 1"


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def acquire(self) -> Any:
        conn = self._conn

        class _Ctx:
            async def __aenter__(self) -> _Conn:
                return conn

            async def __aexit__(self, *_: object) -> None:
                return None

        return _Ctx()


async def test_scope_sets_role_and_owner_in_one_round_trip() -> None:
    """一条语句两件事。Repo 的每个方法各取一次连接，两倍往返在跨区连库时能感觉到。"""
    conn = _Conn()
    await scope_to_user(conn, USER)

    [(sql, args)] = conn.statements
    assert "set_config('role', $1, false)" in sql
    assert "set_config('app.user_id', $2, false)" in sql
    assert args == ("bluebower_app", USER)


async def test_user_id_is_a_parameter_not_string_interpolation() -> None:
    """`SET ROLE` 不能带参数，`set_config` 可以 —— 于是 user_id 不必拼进 SQL 文本。"""
    conn = _Conn()
    await scope_to_user(conn, "'; DROP TABLE listing; --")

    [(sql, args)] = conn.statements
    assert "DROP TABLE" not in sql
    assert args[1] == "'; DROP TABLE listing; --"


async def test_reset_puts_the_connection_back() -> None:
    conn = _Conn()
    await reset_scope(conn)
    assert conn.statements == [("RESET ROLE", ())]


async def test_repo_scopes_and_restores_around_every_query() -> None:
    """绑了用户的 Repo：取连接时绑，用完还原 —— 中间那条查询才是被保护的那条。"""
    conn = _Conn()
    repo = Repo(_Pool(conn), user_id=USER)  # type: ignore[arg-type]

    async with repo.acquire():
        pass

    assert [sql for sql, _ in conn.statements][-1] == "RESET ROLE"
    assert len(conn.statements) == 2


async def test_repo_without_a_user_stays_owner() -> None:
    """系统路径（eval、脚本、worker 找「谁有待办」）本来就跨用户，不该被策略挡住。"""
    conn = _Conn()
    repo = Repo(_Pool(conn))  # type: ignore[arg-type]

    async with repo.acquire():
        pass

    assert conn.statements == []
