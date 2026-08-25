"""同一版文案只调研一次。design.md §3.3 / §5.1.4。

## 这条测试挡的是一笔已经花掉的钱

实测库里 **16 份报告只覆盖 9 个快照**，7 份是重复的，相隔从 27 分钟到 3 天 ——
按 $0.073/次算，$1.31 的调研花费里约 $0.51 是重复付的。

重复**不是并发造成的**。`ReusePlan.reuse_research` 只在季度基线变化那一条分支为真；
never_scored / listing_changed / ttl_expired / forced 四种失效原因都会重新调研，
哪怕这个快照昨天刚查过。而调研的语义是「关于这一版文案的客观事实」——
文案没变，事实就没变。

所以两层：**幂等**挡顺序重复（今天就在漏钱），**单飞锁**挡并发竞态
（多副本 + 多用户之后才会出现，`advisory lock` 锁的是用户，不是房源）。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from bluebower_contracts import ResearchReport
from bluebower_worker.graph import make_research_node

pytestmark = pytest.mark.asyncio


def _report(listing_id: str, claim: str) -> ResearchReport:
    return ResearchReport(
        listing_id=listing_id,
        findings=[],
        premium_attribution=[],
        red_flags=[claim],
        unresolved_questions=[],
        confidence="medium",
        degraded=False,
    )


class _Repo:
    """只实现 `_research` 用到的那两个方法。"""

    def __init__(self, *, existing: ResearchReport | None = None, acquired: bool = True) -> None:
        self.existing = existing
        self.acquired = acquired
        self.lookups = 0
        self.lock_taken = 0

    async def research_for_snapshot(self, snapshot_id: int) -> ResearchReport | None:
        self.lookups += 1
        return self.existing

    @asynccontextmanager
    async def research_lock(self, listing_id: str) -> AsyncGenerator[bool]:
        if self.acquired:
            self.lock_taken += 1
        yield self.acquired


async def _run_research_node(repo: _Repo, monkeypatch: pytest.MonkeyPatch) -> Any:
    """直接跑工厂产出的节点 —— 不去编译好的图里掏内部属性。"""
    calls: list[str] = []

    async def fake_research(state: Any, **_: Any) -> Any:
        calls.append(state["listing_id"])
        return {"research": _report(state["listing_id"], "freshly researched")}

    monkeypatch.setattr("bluebower_worker.graph.research_node", fake_research)

    node = make_research_node(
        repo=repo,  # type: ignore[arg-type]
        client=None,  # type: ignore[arg-type]
        tools=[],
        fixed_depth=False,
        listing_snapshot_id=7,
    )
    out = await node({"listing_id": "rea-1", "research_rounds": 0})  # type: ignore[arg-type]
    return out, calls


async def test_a_snapshot_already_researched_is_not_researched_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**本文件最重要的一条。** 这是今天就在漏的那笔钱。"""
    repo = _Repo(existing=_report("rea-1", "already known"))
    out, calls = await _run_research_node(repo, monkeypatch)

    assert calls == [], "已经有这一版文案的调研了，不该再调一次模型"
    assert out["research"].red_flags == ["already known"]
    assert repo.lock_taken == 0, "幂等命中时连锁都不用拿"


async def test_a_fresh_snapshot_does_get_researched(monkeypatch: pytest.MonkeyPatch) -> None:
    """防重不能防过头 —— 没查过的快照必须真的去查。"""
    repo = _Repo(existing=None)
    out, calls = await _run_research_node(repo, monkeypatch)

    assert calls == ["rea-1"]
    assert repo.lock_taken == 1, "自己跑之前要先拿到单飞锁"
    assert out["research"].red_flags == ["freshly researched"]


async def test_losing_the_lock_waits_instead_of_paying_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """抢不到锁 = 别人正在跑。等它落库，然后白拿 —— 而不是自己再花一次钱。"""
    repo = _Repo(existing=None, acquired=False)

    async def appears_on_second_look(snapshot_id: int) -> ResearchReport | None:
        repo.lookups += 1
        return _report("rea-1", "from the other worker") if repo.lookups > 1 else None

    repo.research_for_snapshot = appears_on_second_look  # type: ignore[method-assign]
    monkeypatch.setattr("bluebower_worker.graph.RESEARCH_POLL_S", 0.01)

    out, calls = await _run_research_node(repo, monkeypatch)

    assert calls == [], "别人跑出来的结果拿来用，不重复付钱"
    assert out["research"].red_flags == ["from the other worker"]


async def test_waiting_forever_is_worse_than_paying_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """⚠️ 等不到就自己跑。

    对方可能卡住或崩了，而一个候选拿不到调研就只能降级评分。宁可偶尔多花 $0.073，
    也不要让一次锁等待把分数质量拉下来 —— **省钱不是这套系统的第一目标**。
    """
    repo = _Repo(existing=None, acquired=False)
    monkeypatch.setattr("bluebower_worker.graph.RESEARCH_POLL_S", 0.01)
    monkeypatch.setattr("bluebower_worker.graph.RESEARCH_WAIT_S", 0.03)

    out, calls = await _run_research_node(repo, monkeypatch)

    assert calls == ["rea-1"], "等超时之后必须自己跑，不能让候选空着手进 valuation"
    assert out["research"].red_flags == ["freshly researched"]
