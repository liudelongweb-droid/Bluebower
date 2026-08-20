"""Research Agent 的工具面。design.md §3.3。

工具描述要**规定何时调用**，不只说明它做什么 —— 近期 Opus 模型对工具的
触发更保守，把触发条件写进 description 对 should-call 率有可测的提升。

## 查表的归查表，搜索的归搜索

学区、规划分区与叠加层、所临道路等级、最近火车站，全是**登记事实**，各有权威数据
源，所以走确定性通道（`bluebower_collector`），由工具直接查表返回。让模型去搜同一
件事的后果见 `collector/vicmap.py` 的模块 docstring：拿地址去搜索引擎，返回的是同
一条街上**另一个门牌号**的土地面积 —— 数量级对、格式对、不报错，最难发现的那种错。

`WEB_SEARCH` / `WEB_FETCH` 留给真正需要检索与推理的部分（规划公告、周边在建项目、
新闻），它们的域名白名单也仍然只有政府站点。
"""

from __future__ import annotations

from typing import Any

import httpx
from anthropic import beta_async_tool
from bluebower_collector import (
    ZoneIndex,
    fetch_nearby_stations,
    fetch_planning,
    geocode_one,
)
from bluebower_memory import Repo
from bluebower_telemetry import tool_span

# 服务端工具。⚠️ 用 _20260209 变体（自带 dynamic filtering，内部已在用
# code execution）——**不要再单独声明 code_execution**，两个执行环境会让模型混乱。
WEB_SEARCH_TOOL: dict[str, Any] = {
    "type": "web_search_20260209",
    "name": "web_search",
    "max_uses": 5,
    # 出站白名单在 K8s NetworkPolicy 层也有一份（§8.4）
    "allowed_domains": [
        "land.vic.gov.au",
        "discover.data.vic.gov.au",
        "data.melbourne.vic.gov.au",
        "planning.vic.gov.au",
        "vic.gov.au",
    ],
}

WEB_FETCH_TOOL: dict[str, Any] = {
    "type": "web_fetch_20260209",
    "name": "web_fetch",
    "max_uses": 5,
    "max_content_tokens": 20_000,
}


def build_client_tools(
    repo: Repo,
    *,
    zones: ZoneIndex | None = None,
    geocode_api_key: str | None = None,
) -> list[Any]:
    """客户端工具 —— 读自己的 Postgres 与几个政府开放数据源。

    闭包持有 repo 而非全局单例：eval 时可注入 fixture 库跑离线 trajectory eval。

    `zones` 与 `geocode_api_key` 由装配层注入（worker 的 `main.py`），**缺哪个就
    降级哪个工具**：没有学区索引时 `get_school_zones` 明说"未配置"，而不是让整个
    调研阶段起不来 —— 与 within_zone 准则记 UNKNOWN 是同一套原则。
    """

    async def resolve_point(address: str) -> tuple[float, float] | None:
        """地址 → 坐标。三个地理工具共用这一步。

        先查自己的库（房源坐标是采集时就存好的，免费且与评分用的是同一个点），
        查不到再 geocode。**两个都没有就返回 None**，由工具说明"定不了位"——
        拿一个错的点去查规划分区，返回的是隔壁地块的事实，而那不会报错。
        """
        if point := await repo.coordinates_for_address(address):
            return point
        if geocode_api_key:
            async with httpx.AsyncClient() as client:
                return await geocode_one(client, address, api_key=geocode_api_key)
        return None

    @beta_async_tool
    async def get_suburb_medians(suburb: str, property_type: str) -> str:
        """Median sale price and four-quarter trend published by the Victorian
        government for a given suburb and property type.

        Call this whenever a claim depends on the local market baseline — for
        example to judge whether an asking price deviates, or whether the suburb
        is trending up or down. The data is quarterly aggregate, not individual
        sales.
        """
        with tool_span("get_suburb_medians"):
            from bluebower_contracts import PropertyType

            ctx = await repo.market_context(suburb, PropertyType(property_type))
            return (
                f"{suburb} / {property_type}: median AUD {ctx.vic_median_price:,}, "
                f"four-quarter trend {ctx.vic_median_trend_4q:+.1%}, "
                f"baseline published {ctx.baseline_published_at:%Y-%m-%d}"
            )

    @beta_async_tool
    async def get_school_zones(address: str) -> str:
        """The public school zones (primary / secondary) this address falls in.

        Call this when the asking price is above the suburb median and you need
        to judge whether the premium is explained by the school zone.
        """
        with tool_span("get_school_zones"):
            if zones is None:
                return (
                    "School zone data is not loaded on this deployment. Say so rather "
                    "than inferring a zone from the suburb name — zones cut across suburbs."
                )
            point = await resolve_point(address)
            if point is None:
                return (
                    f"Could not resolve {address} to a coordinate, so no zone lookup was possible."
                )
            matches = zones.lookup(*point)
            if not matches:
                return (
                    f"{address} falls outside every Year 7 zone in the dataset. This is "
                    "usually a coordinate just off a boundary, so treat it as unknown "
                    "rather than as 'no school'."
                )
            listed = "; ".join(
                f"{z.school_name} ({z.year_level}, {z.boundary_year} boundaries)" for z in matches
            )
            return (
                f"{address} is inside: {listed}. Quote the boundary year whenever you use "
                "this — the Department redraws zones annually and publishes them for "
                "enrolment decisions, not for property purchases."
            )

    @beta_async_tool
    async def get_planning_data(address: str) -> str:
        """Planning zone, overlays (heritage / development) and the road class of
        the street this address fronts.

        Call this when you need to judge red flags such as "fronts a main road",
        "planned development nearby" or "heritage restrictions".
        """
        with tool_span("get_planning_data"):
            point = await resolve_point(address)
            if point is None:
                return f"Could not resolve {address} to a coordinate, so no planning lookup was possible."
            async with httpx.AsyncClient() as client:
                record = await fetch_planning(client, *point)

            parts: list[str] = []
            if record.zone_code:
                zone = f"{record.zone_code}"
                if record.zone_description:
                    zone += f" — {record.zone_description.title()}"
                parts.append(f"planning zone {zone}")
            if record.lga:
                parts.append(f"LGA {record.lga.title()}")
            # 空叠加层集合是结论，不是缺失 —— 必须说出来，否则模型会以为没查。
            parts.append(
                f"overlays {', '.join(record.overlays)}"
                if record.overlays
                else "no planning overlays"
            )
            if record.fronting_road:
                label = record.road_class_label() or "unclassified"
                parts.append(f"fronts {record.fronting_road} ({label})")
            return f"{address}: " + "; ".join(parts) + "."

    @beta_async_tool
    async def get_transport_access(address: str) -> str:
        """Nearest train/tram stop with walking distance, plus an estimated
        commute time to the CBD.

        Call this when the preferences include a commute requirement, or when you
        need to explain a premium or a discount.
        """
        with tool_span("get_transport_access"):
            point = await resolve_point(address)
            if point is None:
                return f"Could not resolve {address} to a coordinate, so no station lookup was possible."
            async with httpx.AsyncClient() as client:
                stations = await fetch_nearby_stations(client, *point)

            # ⚠️ 这个边界必须写进返回值本身。只说「附近没有车站」会被读成
            # 「这里没有公共交通」，而墨尔本东区大片区域是电车与公交覆盖的。
            caveat = (
                " This source covers train stations only — trams and buses are not in it, "
                "so absence here is not absence of public transport."
            )
            if not stations:
                return f"No train station within 3 km of {address}.{caveat}"
            listed = "; ".join(f"{s.name} {s.distance_m} m" for s in stations)
            return (
                f"Train stations near {address} (straight-line, not walking distance): "
                f"{listed}.{caveat}"
            )

    return [get_suburb_medians, get_school_zones, get_planning_data, get_transport_access]


def build_research_tools(
    repo: Repo,
    *,
    zones: ZoneIndex | None = None,
    geocode_api_key: str | None = None,
) -> list[Any]:
    return [
        *build_client_tools(repo, zones=zones, geocode_api_key=geocode_api_key),
        WEB_SEARCH_TOOL,
        WEB_FETCH_TOOL,
    ]
