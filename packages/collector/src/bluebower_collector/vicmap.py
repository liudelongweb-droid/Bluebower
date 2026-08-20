"""Vicmap Property —— 坐标 → 地块 → 土地面积。design.md §2。

**为什么值得单独接一个数据源**：REA 的 `propertySizes.land` 经常是 null（实测 6 条
主房源里缺 1 条），而土地面积是 `land` 准则的输入，权重仅次于通勤。缺了它，该房源
在这条准则上只能记「无法确定」。

**为什么是查表而不是让 agent 去搜**：地块面积是登记事实，不是需要推理的结论。
实测拿同一个地址去搜索引擎，返回的是同一条街上**另一个门牌号**的面积 —— 数量级
对、格式对、不会报错，正是最难发现的那种错。确定性数据就该走确定性通道
（CLAUDE.md：Numeric work stays in code）。

数据源：Vicmap Property，Victorian Government，**CC BY 4.0**，
`https://opendata.maps.vic.gov.au/geoserver/wfs`，匿名可访问、无需 API key。
同一个 WFS 上还有 `plan_overlay`（heritage / flood / bushfire 叠加层），
将来可以用**完全相同的点查**拿到 —— 那些才是真正可核查的 red flag。

⚠️ 学区边界**不在**这个 WFS 上，是 education.vic.gov.au 的 ZIP（EPSG:3111），
需要另一条路径。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from pyproj import Transformer

log = logging.getLogger(__name__)

WFS_URL = "https://opendata.maps.vic.gov.au/geoserver/wfs"
PARCEL_LAYER = "open-data-platform:v_parcel_mp"

_TO_MGA55 = Transformer.from_crs("EPSG:4326", "EPSG:28355", always_xy=True)
"""GDA94 → MGA zone 55（墨尔本）。

`always_xy=True` 强制两端都用 (x, y) = (经度, 纬度) 顺序 —— pyproj 默认会遵循
EPSG 官方轴序，对 4326 就是纬度在前。这个开关和下面 CQL 的轴序陷阱是同一类问题，
只是这里能一次性关掉。
"""


@dataclass(slots=True, frozen=True)
class Parcel:
    """一个地块。`area_sqm` 由多边形反算 —— Vicmap 的属性里**没有**面积字段。"""

    spi: str
    """Standard Parcel Identifier，如 `1\\PS724341`。地块的稳定标识。"""
    area_sqm: int
    lga_code: str | None
    """地方政府区代码。57 Relowe → 372 = Whitehorse。"""


def _ring_area(ring: list[list[float]]) -> float:
    """投影平面上的鞋带公式。GeoJSON 环首尾点重合，取模索引天然处理。"""
    pts = [_TO_MGA55.transform(lon, lat) for lon, lat in ring]
    total = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def polygon_area_sqm(geom: dict[str, Any]) -> float:
    """外环减内环。地块偶有洞（被内部道路或他人地块贯穿）。"""
    raw = geom["coordinates"]
    polys = raw if geom["type"] == "MultiPolygon" else [raw]
    return sum(_ring_area(p[0]) - sum(_ring_area(h) for h in p[1:]) for p in polys)


async def fetch_parcel(
    client: httpx.AsyncClient, latitude: float, longitude: float
) -> Parcel | None:
    """点在多边形内的判定交给服务端。

    ⚠️ **CQL 过滤器里是 `POINT(纬度 经度)`，与返回的 GeoJSON 相反。**

    WFS 2.0 按 EPSG:4326 的官方轴序（纬度在前）解释过滤器，而 GeoJSON 规范强制
    经度在前 —— 同一次请求里两种顺序并存。写反了**不抛异常、不返回错误码**，
    只是返回空 FeatureCollection，与「这个坐标确实没有地块」完全无法区分。
    实测就是这样：六条房源全部静默返回空，看起来像数据源没有覆盖。

    `find_parcels` 里的哨兵检查是针对这个失败模式的第二道防线。

    用点查而不是 bbox：bbox 会带回一圈邻居地块，再由本地挑一个 —— 那等于把
    「哪个才是这套房子的地块」这个判断从服务端搬到本地，还得自己实现点在多边形内。
    """
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeName": PARCEL_LAYER,
        "outputFormat": "application/json",
        "CQL_FILTER": f"INTERSECTS(geom, POINT({latitude} {longitude}))",
    }
    response = await client.get(WFS_URL, params=params, timeout=60.0)
    response.raise_for_status()
    # 显式标注：`.json()` 返回 Any，不标的话下面 sort 的 lambda 参数类型未知，
    # strict 模式会把它记成 error 而非 warning（reportUnknownLambdaType）。
    features: list[dict[str, Any]] = response.json().get("features") or []
    if not features:
        return None

    if len(features) > 1:
        # 一个点落进多个地块通常意味着重叠的历史地块（细分前后并存）。
        # 取面积最小的：细分后的现势地块才是这套房子实际占有的那块。
        features.sort(key=lambda f: polygon_area_sqm(f["geometry"]))
        log.debug("坐标 (%s, %s) 命中 %d 个地块，取最小者", latitude, longitude, len(features))

    feature = features[0]
    props = feature["properties"]
    return Parcel(
        spi=str(props.get("parcel_spi") or ""),
        area_sqm=round(polygon_area_sqm(feature["geometry"])),
        lga_code=props.get("parcel_lga_code"),
    )


async def find_parcels(
    client: httpx.AsyncClient, points: dict[str, tuple[float, float]]
) -> dict[str, Parcel]:
    """批量查询。key 是调用方的房源标识，只对有坐标的房源调用。

    **哨兵**：全部落空几乎不可能是真相 —— 维州所有已登记土地都有地块，而房源坐标
    来自 REA 自己的 geocode。真出现全空，压倒性的可能是轴序写反或图层改名，
    此时静默返回空字典会让上游把「查询坏了」误当成「这批房源都没有地块数据」。
    这与 `vic_sales` 里那个 suburb 行数区间检查是同一个思路：对**结果的形状**
    做合理性判断，而不只是对单条记录做校验。
    """
    found: dict[str, Parcel] = {}
    for key, (latitude, longitude) in points.items():
        try:
            if parcel := await fetch_parcel(client, latitude, longitude):
                found[key] = parcel
        except httpx.HTTPError:
            log.warning("%s: Vicmap 查询失败", key, exc_info=True)

    if points and not found:
        raise RuntimeError(
            f"Vicmap 对 {len(points)} 个坐标全部返回空 —— 几乎必然是 CQL 轴序写反或"
            f"图层 {PARCEL_LAYER} 已改名，而不是这些地址真的没有地块。"
        )
    return found


# ════════════════════════════════════════════════ 规划 · 道路 · 火车站
#
# 同一个 WFS、同一套点查机制（含上面那条轴序陷阱），只是换图层 —— 模块开头
# docstring 里预告的「将来可以用完全相同的点查拿到」，就是这一段。
#
# 这三样都是**登记事实**，不是需要推理的结论，所以走确定性通道：调研 agent 拿到
# 的是查表结果，而不是它自己去搜出来的说法（理由见模块 docstring 里那个「同一条街
# 上另一个门牌号」的实测）。

PLAN_ZONE_LAYER = "open-data-platform:plan_zone"
PLAN_OVERLAY_LAYER = "open-data-platform:plan_overlay"
ROAD_LAYER = "open-data-platform:tr_road"
RAIL_STATION_LAYER = "open-data-platform:vmlite_tr_rail_station"

ROAD_CLASS: dict[int, str] = {
    0: "freeway",
    1: "highway",
    2: "arterial road",
    3: "sub-arterial / collector road",
    4: "collector road",
    5: "local street",
}
"""Vicmap 的 `class_code`。**这份对照是实测标定的，不是从文档抄的**：各取 60 条
同名路段样本，Monash Freeway → 0，Princes Highway → 1，Warrigal Road 与
High Street Road → 2，Douglas Street → 5。

它撑起的是 §5 那条负向约束「不临主路」—— 在此之前只有房源文案里的一句
「quiet tree-lined street」，而那是卖方写的。"""

ROAD_SEARCH_RADIUS_M = 60
"""找「这套房临的是哪条街」的半径。60m 实测只命中一条（Douglas Street）；
放到 150m 会带回 13 条，也就是把「临哪条街」变成「附近有哪些街」。"""


@dataclass(slots=True, frozen=True)
class PlanningRecord:
    """一个坐标上的规划事实。"""

    zone_code: str | None
    """如 `GRZ3` —— 一般住宅区第 3 类。"""
    zone_description: str | None
    lga: str | None
    overlays: tuple[str, ...]
    """叠加层代码，如 `VPO1`（植被保护）、`HO123`（历史建筑）、`LSIO`（洪泛）。
    **空元组是有信息量的**：它意味着查过、没有叠加层，而不是没查。"""
    fronting_road: str | None
    road_class: int | None
    """见 `ROAD_CLASS`。"""

    def road_class_label(self) -> str | None:
        if self.road_class is None:
            return None
        return ROAD_CLASS.get(self.road_class, f"class {self.road_class}")


@dataclass(slots=True, frozen=True)
class NearbyStation:
    name: str
    distance_m: int
    """直线距离。**不是步行距离** —— 步行路径要路网寻路，那是 Routes API 的活，
    而这里的用途是「最近的车站是哪个、大概多远」。"""


async def _features(
    client: httpx.AsyncClient, layer: str, cql: str, *, count: int | None = None
) -> list[dict[str, Any]]:
    params: dict[str, str] = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeName": layer,
        "outputFormat": "application/json",
        "CQL_FILTER": cql,
    }
    if count is not None:
        params["count"] = str(count)
    response = await client.get(WFS_URL, params=params, timeout=60.0)
    response.raise_for_status()
    features: list[dict[str, Any]] = response.json().get("features") or []
    return features


def _point_cql(latitude: float, longitude: float) -> str:
    """⚠️ 纬度在前 —— 见 `fetch_parcel` 的 docstring。写反了不报错，只返回空集。"""
    return f"POINT({latitude} {longitude})"


async def fetch_planning(
    client: httpx.AsyncClient, latitude: float, longitude: float
) -> PlanningRecord:
    """规划分区 + 叠加层 + 所临道路等级。三次点查，一次调用。

    **不返回 None**：查得到分区却查不到叠加层是常态（大多数地块没有叠加层），
    把「没有叠加层」和「没查」压成同一个 None 会让调研 agent 无法区分。
    """
    zones = await _features(
        client, PLAN_ZONE_LAYER, f"INTERSECTS(geom, {_point_cql(latitude, longitude)})"
    )
    overlays = await _features(
        client, PLAN_OVERLAY_LAYER, f"INTERSECTS(geom, {_point_cql(latitude, longitude)})"
    )
    roads = await _features(
        client,
        ROAD_LAYER,
        f"DWITHIN(geom, {_point_cql(latitude, longitude)}, {ROAD_SEARCH_RADIUS_M}, meters)",
        count=1,
    )

    zone = zones[0]["properties"] if zones else {}
    road = roads[0]["properties"] if roads else {}
    codes = tuple(
        str(f["properties"].get("zone_code")) for f in overlays if f["properties"].get("zone_code")
    )
    return PlanningRecord(
        zone_code=zone.get("zone_code"),
        zone_description=zone.get("zone_description"),
        lga=zone.get("lga"),
        overlays=codes,
        fronting_road=road.get("ezi_road_name_label") or road.get("ezi_road_name"),
        road_class=road.get("class_code"),
    )


def _metres_between(latitude: float, longitude: float, other_lat: float, other_lon: float) -> int:
    """投影到 MGA55 之后的平面距离。墨尔本都会区内误差可以忽略，而它复用了模块里
    已有的 transformer —— 不必为几公里的距离引入球面公式或第三方库。"""
    x1, y1 = _TO_MGA55.transform(longitude, latitude)
    x2, y2 = _TO_MGA55.transform(other_lon, other_lat)
    return int(((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5)


async def fetch_nearby_stations(
    client: httpx.AsyncClient,
    latitude: float,
    longitude: float,
    *,
    radius_m: int = 3000,
    limit: int = 3,
) -> list[NearbyStation]:
    """半径内的火车站，按直线距离排序。

    ⚠️ **这个图层只有火车站，没有电车站与公交站。** 那两样在 PTV 的 GTFS 里，
    是另一条要入库的数据管线。调用方必须把这个边界说出来 —— 否则「附近没有车站」
    会被读成「这里没有公共交通」，而墨尔本东区大量地方是电车与公交覆盖的。
    """
    features = await _features(
        client,
        RAIL_STATION_LAYER,
        f"DWITHIN(geom, {_point_cql(latitude, longitude)}, {radius_m}, meters)",
    )
    stations: list[NearbyStation] = []
    for feature in features:
        name = feature["properties"].get("name")
        coordinates = (feature.get("geometry") or {}).get("coordinates")
        if not name or not coordinates:
            continue
        station_lon, station_lat = float(coordinates[0]), float(coordinates[1])
        stations.append(
            NearbyStation(
                name=str(name).title(),
                distance_m=_metres_between(latitude, longitude, station_lat, station_lon),
            )
        )
    stations.sort(key=lambda s: s.distance_m)
    return stations[:limit]
