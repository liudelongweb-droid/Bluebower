"""调研工具的降级路径。design.md §3.3。

**工具的失败必须变成一句话，而不是一个异常。** 调研阶段跑在 agent 的工具循环里：
抛出去的异常会让整轮调研中断、候选降级；返回一句"我定不了位"则让模型知道这条
证据缺失、继续用别的证据推理，并把不确定写进 unresolved_questions。

这里钉的就是这个边界：三种"查不到"各自说了什么。
"""

from __future__ import annotations

from typing import Any

from bluebower_collector.school_zones import Zone
from bluebower_curator.tools import build_client_tools

ADDRESS = "35 Douglas Street, Ashwood, Vic 3147"


class _Repo:
    """只实现工具用到的那一个方法。"""

    def __init__(self, point: tuple[float, float] | None) -> None:
        self._point = point
        self.asked: list[str] = []

    async def coordinates_for_address(self, address: str) -> tuple[float, float] | None:
        self.asked.append(address)
        return self._point


class _Zones:
    def __init__(self, zones: list[Zone]) -> None:
        self._zones = zones
        self.asked: list[tuple[float, float]] = []

    def lookup(self, latitude: float, longitude: float) -> list[Zone]:
        self.asked.append((latitude, longitude))
        return self._zones


def _tool(tools: list[Any], name: str) -> Any:
    return next(t for t in tools if t.name == name)


async def test_school_zones_says_when_the_dataset_is_absent() -> None:
    """11MB 的第三方数据不进版本库，所以"没加载"是一个正常部署状态。

    **它必须与"查了、不在任何学区内"读起来不同** —— 否则模型会把"这台机器没数据"
    当成"这套房没有学区"，而后者是会写进 rationale 给用户看的。
    """
    tools = build_client_tools(_Repo((-37.8, 145.0)), zones=None)  # type: ignore[arg-type]

    answer = await _tool(tools, "get_school_zones").call({"address": ADDRESS})

    assert "not loaded" in answer
    assert "zones cut across suburbs" in answer


async def test_school_zones_quotes_the_boundary_year() -> None:
    """发布方声明这些边界是为入学决策设计、逐年重划。年份必须一路带到证据里。"""
    zones = _Zones([Zone(school_name="Ashwood High School", year_level="7", boundary_year="2026")])
    tools = build_client_tools(_Repo((-37.86, 145.09)), zones=zones)  # type: ignore[arg-type]

    answer = await _tool(tools, "get_school_zones").call({"address": ADDRESS})

    assert "Ashwood High School" in answer
    assert "2026 boundaries" in answer
    assert zones.asked == [(-37.86, 145.09)]


async def test_outside_every_zone_reads_as_unknown_not_as_no_school() -> None:
    """坐标落在边界外几米是常事。措辞要让模型知道这是"存疑"而不是"没有"。"""
    tools = build_client_tools(_Repo((-37.86, 145.09)), zones=_Zones([]))  # type: ignore[arg-type]

    answer = await _tool(tools, "get_school_zones").call({"address": ADDRESS})

    assert "unknown" in answer
    assert "no school" in answer  # 「treat it as unknown rather than as 'no school'」


async def test_unresolvable_address_never_reaches_the_network() -> None:
    """定不了位就不查。**拿一个错的点去查规划分区会返回隔壁地块的事实**，
    而那不报错 —— 静默的错误答案比"我不知道"糟得多。

    没有 geocode key 时这里连 httpx 都不会构造，所以这条测试也不需要网络替身。
    """
    repo = _Repo(None)
    tools = build_client_tools(repo, zones=_Zones([]))  # type: ignore[arg-type]

    for name in ("get_school_zones", "get_planning_data", "get_transport_access"):
        answer = await _tool(tools, name).call({"address": ADDRESS})
        assert "Could not resolve" in answer or "not loaded" in answer

    assert repo.asked == [ADDRESS] * 3
