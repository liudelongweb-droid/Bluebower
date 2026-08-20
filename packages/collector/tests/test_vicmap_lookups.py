"""Vicmap 的规划 / 道路 / 火车站点查。design.md §2。

**这三个查询错起来都不报错。** 轴序写反、图层改名、叠加层为空——四种情况在
HTTP 层全是 200 + 空 FeatureCollection，与「这个坐标确实没有这项事实」逐字节
相同。所以这里断言的是**请求长什么样**（纬度在前）与**空集怎么表达**
（`overlays=()` 而不是 None），而不只是「解析得出来」。
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from bluebower_collector.vicmap import (
    ROAD_CLASS,
    PlanningRecord,
    fetch_nearby_stations,
    fetch_planning,
)

LAT, LON = -37.86394885, 145.09722191

ZONE = {
    "properties": {
        "zone_code": "GRZ3",
        "zone_description": "GENERAL RESIDENTIAL ZONE - SCHEDULE 3",
        "lga": "MONASH",
    }
}
OVERLAY = {"properties": {"zone_code": "VPO1"}}
ROAD = {"properties": {"ezi_road_name_label": "Douglas Street", "class_code": 5}}


def _client(responder: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(responder))


def _by_layer(**layers: list[dict[str, Any]]) -> Any:
    """按 typeName 分发，并把每次请求的 CQL 记下来供断言。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("CQL_FILTER", ""))
        layer = request.url.params.get("typeName", "").split(":")[-1]
        return httpx.Response(200, json={"features": layers.get(layer, [])})

    handler.seen = seen  # type: ignore[attr-defined]
    return handler


async def test_planning_reads_zone_overlay_and_road() -> None:
    handler = _by_layer(plan_zone=[ZONE], plan_overlay=[OVERLAY], tr_road=[ROAD])
    async with _client(handler) as client:
        record = await fetch_planning(client, LAT, LON)

    assert record == PlanningRecord(
        zone_code="GRZ3",
        zone_description="GENERAL RESIDENTIAL ZONE - SCHEDULE 3",
        lga="MONASH",
        overlays=("VPO1",),
        fronting_road="Douglas Street",
        road_class=5,
    )
    assert record.road_class_label() == ROAD_CLASS[5] == "local street"


async def test_cql_puts_latitude_first() -> None:
    """⚠️ WFS 2.0 按 EPSG:4326 官方轴序读过滤器（纬度在前），而返回的 GeoJSON 是
    经度在前。写反了返回空集，与「这里没有规划分区」无法区分 —— 实测栽过一次。"""
    handler = _by_layer(plan_zone=[ZONE])
    async with _client(handler) as client:
        await fetch_planning(client, LAT, LON)

    assert all(f"POINT({LAT} {LON})" in cql for cql in handler.seen)  # type: ignore[attr-defined]
    assert not any(f"POINT({LON} {LAT})" in cql for cql in handler.seen)  # type: ignore[attr-defined]


async def test_no_overlays_is_a_finding_not_a_gap() -> None:
    """大多数地块没有叠加层。空元组必须能与「没查」区分开 —— 前者是结论。"""
    handler = _by_layer(plan_zone=[ZONE], plan_overlay=[], tr_road=[ROAD])
    async with _client(handler) as client:
        record = await fetch_planning(client, LAT, LON)

    assert record.overlays == ()
    assert record.zone_code == "GRZ3"


async def test_missing_zone_does_not_lose_the_road() -> None:
    """三次点查各自独立：分区查不到不该让「临哪条街」一起消失。"""
    handler = _by_layer(plan_zone=[], plan_overlay=[], tr_road=[ROAD])
    async with _client(handler) as client:
        record = await fetch_planning(client, LAT, LON)

    assert record.zone_code is None
    assert record.fronting_road == "Douglas Street"
    assert record.road_class_label() == "local street"


def _station(name: str, lat: float, lon: float) -> dict[str, Any]:
    return {
        "properties": {"name": name},
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


async def test_stations_come_back_nearest_first() -> None:
    """WFS 不保证顺序，而「最近的车站」正是这个工具唯一要回答的问题。"""
    handler = _by_layer(
        vmlite_tr_rail_station=[
            _station("ALAMEIN", -37.8720, 145.0800),
            _station("HOLMESGLEN", -37.8750, 145.0980),
        ]
    )
    async with _client(handler) as client:
        stations = await fetch_nearby_stations(client, LAT, LON)

    assert [s.name for s in stations] == ["Holmesglen", "Alamein"]
    assert stations[0].distance_m < stations[1].distance_m
    # 直线距离，量级要对得上：两站都在两公里内。
    assert all(0 < s.distance_m < 2_500 for s in stations)


async def test_station_without_geometry_is_skipped() -> None:
    """少数要素缺 geometry。跳过它，而不是让整次查询抛 KeyError。"""
    broken = {"properties": {"name": "GHOST"}, "geometry": None}
    handler = _by_layer(vmlite_tr_rail_station=[broken, _station("ALAMEIN", -37.8720, 145.0800)])
    async with _client(handler) as client:
        stations = await fetch_nearby_stations(client, LAT, LON)

    assert [s.name for s in stations] == ["Alamein"]


async def test_empty_result_is_not_an_error() -> None:
    handler = _by_layer(vmlite_tr_rail_station=[])
    async with _client(handler) as client:
        assert await fetch_nearby_stations(client, LAT, LON) == []


def test_road_class_scale_is_the_measured_one() -> None:
    """这份对照是实测标定的（Monash Freeway → 0，Warrigal Road → 2，
    Douglas Street → 5）。改动它等于改动「临不临主路」的判据。"""
    assert ROAD_CLASS[0] == "freeway"
    assert ROAD_CLASS[2] == "arterial road"
    assert ROAD_CLASS[5] == "local street"
    assert json.dumps(ROAD_CLASS)  # 可序列化 —— 它会进 evidence
