"""常驻消费循环。design.md §8.2（worker 是 Deployment，不是 Job）。

**这里守的是三件在「跑一轮就退出」时不存在的事**：

  ① 一个用户跑挂了不能带走整个进程 —— 那在 k8s 上是 CrashLoopBackOff，
     所有人都不再被处理。譬如没设偏好的用户收藏了房源：入队成功，
     `current_preference()` 抛 LookupError，而那条工作项会一直在队列里。
  ② 存量重评按自己的节奏 —— 把失效查询也塞进 2 秒的轮询，等于每 2 秒为每个
     有收藏的用户重放一次硬过滤，零模型成本但纯属数据库空转。
  ③ 同一个用户同时只有一个副本在跑 —— KEDA 最多拉起 3 个，而存量 lane 不走
     队列（它是一条 SQL，每个副本都查得到同一批候选），钱会花两份。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from bluebower_worker.main import (
    _refuse_restricted_role,  # pyright: ignore[reportPrivateUsage]
    _serve,  # pyright: ignore[reportPrivateUsage]
)
from bluebower_worker.runner import RunReport
from bluebower_worker.settings import WorkerSettings


class _FakeQueue:
    """`_serve` 只用 `pending_users`。每次调用记一笔，到 `stop_after` 次置停止位。"""

    def __init__(self, users: list[str], stop: asyncio.Event, *, stop_after: int) -> None:
        self._users = users
        self.stop = stop
        self._stop_after = stop_after
        self.calls = 0

    async def pending_users(self, *, limit: int = 32) -> list[str]:
        self.calls += 1
        if self.calls >= self._stop_after:
            self.stop.set()
        return list(self._users)


class _FakeConn:
    def __init__(self, favorites: list[str], *, lock: bool) -> None:
        self._favorites = favorites
        self._lock = lock
        self.fetches = 0

    async def fetch(self, _sql: str, *_args: object) -> list[dict[str, str]]:
        self.fetches += 1
        return [{"user_id": u} for u in self._favorites]

    async def fetchval(self, _sql: str, *_args: object) -> bool:
        return self._lock  # pg_try_advisory_lock / pg_advisory_unlock


class _FakePool:
    def __init__(self, favorites: list[str] | None = None, *, lock: bool = True) -> None:
        self.conn = _FakeConn(favorites or [], lock=lock)

    def acquire(self) -> Any:
        conn = self.conn

        class _Ctx:
            async def __aenter__(self) -> _FakeConn:
                return conn

            async def __aexit__(self, *_: object) -> None:
                return None

        return _Ctx()


class _FakeRepo:
    def for_user(self, user_id: str) -> str:
        return user_id


class _FakeOrchestrator:
    """记录每个用户被跑了几轮；`failing` 里的用户每次都抛。"""

    def __init__(self, failing: set[str] | None = None) -> None:
        self.runs: list[str] = []
        self._failing = failing or set()
        self._bound = ""

    def for_user(self, repo: Any) -> _FakeOrchestrator:
        self._bound = str(repo)
        return self

    async def run_once(self) -> RunReport:
        user_id = self._bound
        self.runs.append(user_id)
        if user_id in self._failing:
            raise LookupError(f"user {user_id} 没有偏好")
        return RunReport(run_id="run_test", user_id=user_id, scored=1)


def _settings(**overrides: float) -> WorkerSettings:
    return WorkerSettings(
        poll_interval_seconds=0.001,
        sweep_interval_seconds=3600.0,
        user_error_backoff_seconds=3600.0,
        **overrides,  # type: ignore[arg-type]
    )


async def _serve_with(
    queue: _FakeQueue, pool: _FakePool, orchestrator: _FakeOrchestrator, settings: WorkerSettings
) -> int:
    return await _serve(
        pool,  # type: ignore[arg-type]
        _FakeRepo(),  # type: ignore[arg-type]
        queue,  # type: ignore[arg-type]
        orchestrator,  # type: ignore[arg-type]
        settings,
        queue.stop,
    )


async def test_one_failing_user_does_not_stop_the_loop() -> None:
    """bob 每轮都抛 —— alice 照跑，进程不退。"""
    stop = asyncio.Event()
    queue = _FakeQueue(["bob", "alice"], stop, stop_after=4)
    orchestrator = _FakeOrchestrator(failing={"bob"})

    await _serve_with(queue, _FakePool(), orchestrator, _settings())

    assert orchestrator.runs.count("alice") >= 2
    # 退避 1 小时 ⇒ 这几轮里 bob 只被试了一次，而不是每轮都失败刷屏。
    assert orchestrator.runs.count("bob") == 1


async def test_stale_sweep_runs_on_its_own_cadence() -> None:
    """队列空、只有收藏的用户：启动扫一次，之后到间隔才再扫。"""
    stop = asyncio.Event()
    queue = _FakeQueue([], stop, stop_after=5)
    pool = _FakePool(favorites=["carol"])
    orchestrator = _FakeOrchestrator()

    await _serve_with(queue, pool, orchestrator, _settings())

    assert orchestrator.runs == ["carol"]
    assert pool.conn.fetches == 1


async def test_user_already_running_elsewhere_is_skipped() -> None:
    """拿不到 advisory lock = 另一个副本正在为他跑。跳过，不重复花钱。"""
    stop = asyncio.Event()
    queue = _FakeQueue(["alice"], stop, stop_after=3)
    orchestrator = _FakeOrchestrator()

    await _serve_with(queue, _FakePool(lock=False), orchestrator, _settings())

    assert orchestrator.runs == []


async def test_returns_terminal_total_across_cycles() -> None:
    """返回值仍是 §3.1.3 那个可断言的终态计数 —— 常驻只是把它累加起来。"""
    stop = asyncio.Event()
    queue = _FakeQueue(["alice"], stop, stop_after=3)
    orchestrator = _FakeOrchestrator()

    total = await _serve_with(queue, _FakePool(), orchestrator, _settings())

    assert total == len(orchestrator.runs) > 0


# ════════════════════════════════════════════ 连错账号


class _RoleConn:
    def __init__(self, role: str) -> None:
        self._role = role

    async def fetchval(self, _sql: str, *_args: object) -> str:
        return self._role


class _RolePool:
    def __init__(self, role: str) -> None:
        self._role = role

    def acquire(self) -> Any:
        conn = _RoleConn(self._role)

        class _Ctx:
            async def __aenter__(self) -> _RoleConn:
                return conn

            async def __aexit__(self, *_: object) -> None:
                return None

        return _Ctx()


async def test_worker_refuses_the_restricted_role() -> None:
    """连成 `bluebower_app` 时必须起不来。

    **否则它会安静地空转**：worker 的第一步是跨用户地问「谁有待办」，而受限角色
    在 RLS 下没绑归属就一行都看不见 —— 每 2 秒查一次、每次空集、日志一片祥和，
    队列里的活没人干。把 APP_DATABASE_URL 误填进 DATABASE_URL 就是这个后果。
    """
    with pytest.raises(RuntimeError, match="bluebower_app"):
        await _refuse_restricted_role(_RolePool("bluebower_app"))  # type: ignore[arg-type]


async def test_worker_accepts_the_owner_role() -> None:
    await _refuse_restricted_role(_RolePool("bluebower_pgSQL_admin"))  # type: ignore[arg-type]


class _FlakyQueue(_FakeQueue):
    """前 `fail_times` 次询问抛连接错误，之后恢复正常。"""

    def __init__(
        self, users: list[str], stop: asyncio.Event, *, stop_after: int, fail_times: int
    ) -> None:
        super().__init__(users, stop, stop_after=stop_after)
        self._left = fail_times

    async def pending_users(self, *, limit: int = 32) -> list[str]:
        if self._left > 0:
            self._left -= 1
            self.calls += 1
            raise ConnectionResetError("connection was closed in the middle of operation")
        return await super().pending_users(limit=limit)


async def test_a_dropped_connection_does_not_kill_the_loop() -> None:
    """**实测挂过一次**：笔记本睡了一下，`pending_users()` 抛
    `ConnectionDoesNotExistError`，常驻 worker 就此退出，而队列里的活没人干。

    连接断开对一个跑几天的进程来说是必然事件，不是异常情况 —— 退一个轮询周期
    重试就够，asyncpg 的池会在下次取用时重建连接。
    """
    stop = asyncio.Event()
    queue = _FlakyQueue(["alice"], stop, stop_after=6, fail_times=2)
    orchestrator = _FakeOrchestrator()

    await _serve_with(queue, _FakePool(), orchestrator, _settings())

    # 前两次询问抛错，之后照常把 alice 跑起来 —— 进程活着才谈得上后面这些。
    assert orchestrator.runs.count("alice") >= 1
