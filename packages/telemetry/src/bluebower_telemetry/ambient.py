"""当前候选的 (run_id, listing_id) —— span 属性的兜底来源。design.md §6.2。

**为什么需要这一层**：OTel 的 attribute **不从父 span 继承**，每个 span 各自独立。
`node_span` 从 state 里读 run_id 打在节点 span 上，但 `anthropic_client` 自己开的
`llm.*` span 只设 `gen_ai.*` —— 它的 `run_id` 是 NULL。

而**带成本的恰恰只有 `llm.*` span**，所以后果是 `repo.run_cost(run_id)` 恒为 0：
§6 的成本看板全空，§3.6 的预算熔断永远不触发。和「纳秒时间戳写 timestamptz」
是同一类静默失败 —— 程序不报错、钱照花、护栏形同虚设。

改 `anthropic_client` 去接收 run_id 会把编排上下文渗进模型调用层（那一层刻意
只认 route 和 messages）。用 contextvar 让 processor 在 `on_end` 时兜底补齐，
两边都不用知道对方。

**单独成模块是为了断开 `setup → processor → spans → setup` 的循环导入** ——
这个模块不依赖包内任何东西，两边都能安全 import。
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

_AMBIENT: ContextVar[tuple[str | None, str | None]] = ContextVar(
    "bluebower_ambient_ids", default=(None, None)
)


def ambient_ids() -> tuple[str | None, str | None]:
    """当前上下文的 (run_id, listing_id)。

    ⚠️ processor 必须在 `on_end` 里读它，不能留到 `_write`：`on_end` 与 span 结束
    在同一个 context，而 `_write` 跑在 drain 任务里 —— 那是另一个 context，
    读到的会是默认值 (None, None)。
    """
    return _AMBIENT.get()


@contextmanager
def bind_ids(run_id: str, listing_id: str) -> Generator[None]:
    """把一个候选的 id 绑到当前上下文，退出时还原。由 `candidate_span` 使用。"""
    token = _AMBIENT.set((run_id, listing_id))
    try:
        yield
    finally:
        _AMBIENT.reset(token)


_USER: ContextVar[str | None] = ContextVar("bluebower_ambient_user", default=None)


def ambient_user() -> str | None:
    """当前这一轮属于谁。与 `ambient_ids` 同样必须在 `on_end` 里读。

    **单独一个 contextvar 而不是并进 `_AMBIENT`**：用户是「一轮 run」的属性，
    在整轮里恒定；run_id / listing_id 则每个候选都在变。合并会让每次 `bind_ids`
    都要重复带上一个不会变的值，而漏带一次就是把花费记到 None 上。
    """
    return _USER.get()


@contextmanager
def bind_user(user_id: str) -> Generator[None]:
    """整轮 run 包在这里面。span 的归属、配额、进度流频道都靠它。"""
    token = _USER.set(user_id)
    try:
        yield
    finally:
        _USER.reset(token)
