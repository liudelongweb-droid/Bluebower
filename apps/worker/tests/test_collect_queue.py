"""入队的房源一定会被处理。design.md §3.1.4 第 ❶ 步。

**这里补的是一个静默的洞。** `_collect` 原来只返回失效查询的结果，队列里的 id 只用来
把已经失效的候选提升到增量 lane；一个**入队但并不 stale** 的房源被 consume + ack
之后就没了。于是界面上的「Run now」对一套没变过的房源是空操作 —— 接口回
`enqueued: 1`，worker 报「没有候选」，两边都不报错。

正常流程里这个洞看不见：diff 引擎入队的房源必然也 stale（快照比分数新）。它只在
**显式要求重评**时露出来，而那恰好是那个按钮存在的全部理由。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from bluebower_contracts import Lane, ReusePlan, StaleCandidate
from bluebower_memory.queue import WorkItem
from bluebower_worker.runner import Orchestrator

RUN = "run_test"


# `find_stale` 是 async 的，替身也必须是。写成具名函数而不是 lambda：
# pyright strict 下 lambda 的参数类型是 unknown，十条 error 全来自那里。
USER = "user_test"


def _returns(candidates: list[StaleCandidate]) -> Any:
    async def _stub(_conn: Any, _user_id: str, _cfg: Any = None) -> list[StaleCandidate]:
        return list(candidates)

    return _stub


class _FakeQueue:
    """只实现 `_collect` 用到的两个方法。"""

    def __init__(self, listing_ids: list[str]) -> None:
        self._items = [
            WorkItem(run_id=RUN, listing_id=i, receipt=str(n)) for n, i in enumerate(listing_ids)
        ]
        self.acked: list[str] = []

    async def enqueue(self, run_id: str, listing_id: str, *, user_id: str) -> None: ...

    async def consume(self, *, max_items: int, user_id: str) -> AsyncIterator[WorkItem]:
        for item in self._items[:max_items]:
            yield item

    async def ack(self, item: WorkItem) -> None:
        self.acked.append(item.listing_id)

    async def depth(self, *, user_id: str | None = None) -> int:
        return len(self._items)


class _FakeRepo:
    """`_collect` 用 `acquire()`、`user_id` 与 `still_candidates`；
    `find_stale` 被下面替换掉。"""

    user_id = USER

    def __init__(self, favorited: set[str] | None = None) -> None:
        self._favorited = favorited
        """None = 队列里的都还是候选（常态）。给集合则模拟"入队之后取消收藏或房子卖了"。"""

    async def still_candidates(self, listing_ids: list[str]) -> set[str]:
        if self._favorited is None:
            return set(listing_ids)
        return self._favorited & set(listing_ids)

    def acquire(self) -> Any:
        class _Ctx:
            async def __aenter__(self) -> object:
                return object()

            async def __aexit__(self, *_: object) -> None:
                return None

        return _Ctx()


def _orchestrator(queue: _FakeQueue) -> Orchestrator:
    return Orchestrator(
        repo=_FakeRepo(),  # type: ignore[arg-type]
        queue=queue,  # type: ignore[arg-type]
        client=None,  # type: ignore[arg-type]
        tools=[],
        span_processor=None,  # type: ignore[arg-type]
        budget_cap_usd=5.0,
        redis_url="",
    )


def _stale(listing_id: str, reason: str = "preference_change") -> StaleCandidate:
    return StaleCandidate(
        listing_id=listing_id,
        lane=Lane.BACKFILL,
        plan=ReusePlan(
            reuse_divergence=True,
            reuse_research=True,
            reason=reason,  # type: ignore[arg-type]
            stale_for_hours=5.0,
        ),
    )


async def test_a_queued_listing_that_is_not_stale_still_becomes_a_candidate(
    monkeypatch: Any,
) -> None:
    """**本文件最重要的一条。** 这一条挂了，「Run now」就又变成空操作。"""
    monkeypatch.setattr("bluebower_worker.runner.find_stale", _returns([]))
    queue = _FakeQueue(["rea-unchanged"])

    candidates = await _orchestrator(queue)._collect(RUN)  # pyright: ignore[reportPrivateUsage]

    assert [c.listing_id for c in candidates] == ["rea-unchanged"]
    assert queue.acked == ["rea-unchanged"], "拿了就要 ack —— 否则下一轮重复处理"


async def test_a_forced_candidate_reuses_nothing(monkeypatch: Any) -> None:
    """显式重评走完整流水线。省下的那点复用，抵不上「按了按钮却拿到一份
    复用了旧调研的分数」带来的困惑。"""
    monkeypatch.setattr("bluebower_worker.runner.find_stale", _returns([]))

    [candidate] = await _orchestrator(_FakeQueue(["rea-1"]))._collect(RUN)  # pyright: ignore[reportPrivateUsage]

    assert candidate.plan.force_full
    assert not candidate.plan.reuse_divergence
    assert not candidate.plan.reuse_research
    assert candidate.lane is Lane.INCREMENTAL, "显式请求属于增量 lane，优先处理"


async def test_forced_is_its_own_reason_not_ttl_expired(monkeypatch: Any) -> None:
    """归因不能说谎：「30 天没重评过」与「人点了按钮」在成本复盘时是两件事。"""
    monkeypatch.setattr("bluebower_worker.runner.find_stale", _returns([]))

    [candidate] = await _orchestrator(_FakeQueue(["rea-1"]))._collect(RUN)  # pyright: ignore[reportPrivateUsage]

    assert candidate.plan.reason == "forced"


async def test_a_queued_listing_that_is_stale_is_promoted_not_duplicated(
    monkeypatch: Any,
) -> None:
    """既 stale 又入队时只能出现一次 —— 重复会让同一套房源在一轮里评两次分。"""
    monkeypatch.setattr("bluebower_worker.runner.find_stale", _returns([_stale("rea-both")]))

    candidates = await _orchestrator(_FakeQueue(["rea-both"]))._collect(RUN)  # pyright: ignore[reportPrivateUsage]

    assert len(candidates) == 1
    assert candidates[0].lane is Lane.INCREMENTAL
    assert candidates[0].plan.reason == "preference_change", "提升 lane 不该改写失效原因"


async def test_stale_candidates_survive_without_a_queue(monkeypatch: Any) -> None:
    """存量 lane 不入队（KEDA 只按增量队列深度伸缩）—— 空队列不该清掉它们。"""
    monkeypatch.setattr("bluebower_worker.runner.find_stale", _returns([_stale("rea-backfill")]))

    candidates = await _orchestrator(_FakeQueue([]))._collect(RUN)  # pyright: ignore[reportPrivateUsage]

    assert [c.lane for c in candidates] == [Lane.BACKFILL]


async def test_a_cancelled_favourite_is_dropped_before_it_costs_anything() -> None:
    """入队之后取消收藏 —— **那条工作项不该跑**。

    队列有 20 秒投递延迟（`DELIVERY_DELAY`），取消收藏时 API 会删掉待投递的行。
    但那条删除可能没送到（扩展被关掉、网络断了），所以消费侧再核一次：
    「候选 = 收藏」是这条流水线的定义（§5.1.4），不该有一条绕过它的路。

    ⚠️ 断言里包含 `acked` —— 撤销掉的工作**必须仍然 ack**，否则它会被反复取出、
    反复丢弃，而队列深度永远降不下去。
    """
    queue = _FakeQueue(["rea-cancelled", "rea-kept"])
    orchestrator = Orchestrator(
        repo=_FakeRepo(favorited={"rea-kept"}),  # type: ignore[arg-type]
        queue=queue,  # type: ignore[arg-type]
        client=None,  # type: ignore[arg-type]
        tools=[],
        span_processor=None,  # type: ignore[arg-type]
        budget_cap_usd=5.0,
        redis_url="",
    )
    import bluebower_worker.runner as runner

    runner.find_stale = _returns([])  # type: ignore[assignment]

    candidates = await orchestrator._collect(RUN)  # pyright: ignore[reportPrivateUsage]

    assert [c.listing_id for c in candidates] == ["rea-kept"]
    assert sorted(queue.acked) == ["rea-cancelled", "rea-kept"]
